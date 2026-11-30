# shellcheck shell=bash
# Makes the tool servers' log folders before the gateway starts, and says so when a running gateway cannot use them.
# bootstrap-all.sh's gateway step sends it with the instance file ahead of it, to run as root on the server:
#   cat <instance-file> generic/bootstrap/gateway-logdirs.sh | ssh <host> 'sudo bash -s'
#
# Why: the gateway's drop-in (generic/services/hermes-gateway-hardening.conf.template) makes the file system
# read-only and lists the tool servers' log folders as writable with a leading "-", which systemd honours only if
# the folder exists when the unit starts. A tool server that cannot append to its audit log refuses every call, so a
# gateway started (or left running) before a folder existed has dead tools while its unit says "active". The folders
# are made here, first, and the gateway starts after. A gateway that is already running keeps the sandbox it was
# started with: a full run restarts it later, in the tools step, after the folders exist, but a partial run that skips
# tools leaves the old sandbox, so the script reports that a restart is needed (the check step then fails until it is
# done). It never restarts anything itself: a restart drops the Telegram connection and may cut a coder job.
# Safe to run again: install -d on a folder that exists sets the same mode and changes nothing else.
#   hermes-guard     the AWS, GitHub and vault tool servers' append-only audit logs (guard-lib.sh)
#   hermes-security  the security bot's tool server's audit log, only when ENABLE_SECURITY=yes (security-setup.sh)
# LOG_ROOT is for the tests; on a server it is /var/log.
set -euo pipefail
root="${LOG_ROOT:-/var/log}"
dirs=("$root/hermes-guard")
[ "${ENABLE_SECURITY:-no}" != yes ] || dirs+=("$root/hermes-security")
for d in "${dirs[@]}"; do
  install -d -m 755 "$d"
  echo "log folder $d is there"
done

pid="$(systemctl show -p MainPID --value hermes-gateway.service 2>/dev/null || true)"
if [ "${pid:-0}" -gt 0 ] 2>/dev/null; then
  stale=()
  for d in "${dirs[@]}"; do
    nsenter --target "$pid" --mount -- test -w "$d" || stale+=("$d")
  done
  if [ "${#stale[@]}" -gt 0 ]; then
    unit="$(systemctl show -p Id --value hermes-gateway.service)"
    echo "RESTART NEEDED: the running gateway (pid $pid) was started before ${stale[*]} could be written, so the tool servers"
    echo "that log there refuse every call. Restart it in a quiet moment, with no coder job running (it drops Telegram for"
    echo "a few seconds): sudo systemctl restart $unit. The check step fails until then."
  fi
fi
