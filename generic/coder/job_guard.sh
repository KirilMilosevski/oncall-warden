#!/usr/bin/env bash
# Runs as root before and after every coding job (the unit's ExecStartPre=+ and ExecStopPost=+), ahead of
# reset_home.sh. A claude-runner process alive outside the job escaped it (sshd refuses claude-runner and
# its shell is nologin, so this is the backstop) and could change files between jobs, so it is ended.
# The modes a job could have opened are closed again, and so are ACLs, which chmod leaves in place.
# Every path changed here has a root-owned parent, so a job cannot swap it for a symlink, and the ACL
# walk follows no symlink it meets.
set -euo pipefail
runner=claude-runner
# Killed again on each round, so a process forked during a scan is ended too.
for _ in 1 2 3 4 5; do
  pkill -KILL -u "$runner" || true
  pgrep -u "$runner" >/dev/null || break
  sleep 1
done
if pgrep -u "$runner" >/dev/null; then echo "claude-runner processes survive a kill" >&2; exit 1; fi
chmod 700 "/home/$runner"
chmod 2750 /srv/hermes-coder/outbox
setfacl -R -P -b -k "/home/$runner" /srv/hermes-coder/outbox
