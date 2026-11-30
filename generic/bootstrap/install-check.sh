# shellcheck shell=bash
# The installed state ORDER.md's Verify lists, checked on the server. Sent with the instance file ahead of it:
#   cat <instance-file> generic/bootstrap/install-check.sh | ssh <host> 'EXPECT_GATEWAY=running bash -s'
# EXPECT_GATEWAY is `stopped` before the owner's logins (the rebuild drill) and `running` after bootstrap-all.sh's
# last step. Read-only; exits 1 when a check fails.
fail=0
check() { if "${@:2}" >/dev/null 2>&1; then echo "PASS  $1"; else echo "FAIL  $1"; fail=1; fi; }
empty() { local out; out="$("$@")" || return 1; [ -z "$out" ]; }  # the command must succeed and print nothing
u="${HERMES_USER:?}"
check "$u has no login shell" test "$(getent passwd "$u" | cut -d: -f7)" = /usr/sbin/nologin
check "$u has no extra groups" test "$(id -nG "$u")" = "$u"
check "the gateway unit is enabled" systemctl is-enabled hermes-gateway.service
case "${EXPECT_GATEWAY:-stopped}" in
  running) check "the gateway runs" systemctl is-active hermes-gateway.service ;;
  *) check "the gateway stays stopped" test "$(systemctl is-active hermes-gateway.service)" != active ;;
esac
# sandbox-paths:begin
# A gateway keeps the sandbox it was started with. A tool server's log folder made after that start stays read-only
# to it, and the tool refuses every call while the unit is active (generic/bootstrap/gateway-logdirs.sh).
if [ "${EXPECT_GATEWAY:-stopped}" = running ]; then
  gw_pid="$(systemctl show -p MainPID --value hermes-gateway.service 2>/dev/null || true)"
  if [ "${gw_pid:-0}" -gt 0 ] 2>/dev/null; then
    for d in /var/log/hermes-guard /var/log/hermes-security; do
      [ -d "$d" ] || continue
      check "the running gateway's sandbox can write $d (if not: restart the gateway unit, in a quiet moment)" \
        sudo nsenter --target "$gw_pid" --mount -- test -w "$d"
    done
  fi
fi
# sandbox-paths:end
# sandbox-helper:begin
# Containers get the filesystem view of Podman's helper process. One created inside the gateway's sandbox, or left
# from an earlier start, stops every container while the unit stays active (hermes-bot-user.conf.template).
if [ "${EXPECT_GATEWAY:-stopped}" = running ]; then
  helper_pid_file="/run/user/$(id -u "$u")/libpod/tmp/pause.pid"
  # shellcheck disable=SC2016  # the $ expands inside the inner sh and awk
  check "Podman's helper sees a writable cgroup tree and a live /tmp, without which no container starts (if not: restart the gateway unit)" \
    sudo sh -c 'pid=$(cat "$1") && awk '\''$5 == "/sys/fs/cgroup" && $6 ~ /(^|,)ro(,|$)/ { bad = 1 } $5 == "/tmp" && $4 ~ /\/\/deleted$/ { bad = 1 } END { exit bad }'\'' "/proc/$pid/mountinfo"' _ "$helper_pid_file"
fi
# sandbox-helper:end
check "the sandbox firewall is active" systemctl is-active hermes-sandbox-firewall.service
check "the per-user jump is in OUTPUT" sudo sh -c 'iptables -w -S OUTPUT | grep -q -- "-j HERMES-BOT-USERS"'
check "$u can read the vault" sudo -u "$u" test -r /srv/hermes-notes/vault
check "no file in $u's home belongs to root" empty sudo find "/home/$u" -user root -print -quit
for m in github:GITHUB vault:VAULT_SEARCH; do
  name="hermes-${m%%:*}-tools"; flag="ENABLE_${m#*:}"
  if [ "${!flag:-yes}" = yes ]; then check "$name is installed" test -d "/usr/local/lib/$name"
  else check "$name is not installed ($flag=no)" test ! -e "/usr/local/lib/$name"; fi
done
check "a stranger's message to chief is ignored" sudo grep -qx 'unauthorized_dm_behavior: ignore' "/home/$u/.hermes/config.yaml"
check "one conversation with chief stops after 25 model turns" sudo grep -Eqx ' +max_turns: 25' "/home/$u/.hermes/config.yaml"
# The guardrails on chief's tool servers: a valid policy, the code as pinned, and a log the service cannot rewrite.
for svc in aws-tools github-tools vault-tools; do
  [ -d "/usr/local/lib/hermes-$svc" ] || continue
  check "$svc: the policy is valid and the code matches its pinned sums" sudo python3 -I -c "import sys; sys.path.insert(0, '/usr/local/lib/hermes-$svc'); import hermes_guard as g; g.load_policy('/etc/hermes-$svc/policy.json'); g.check_pinned('/usr/local/lib/hermes-$svc', '/etc/hermes-$svc/pinned.sha256')"
  check "$svc: the audit log is append-only" sudo sh -c "lsattr /var/log/hermes-guard/$svc.log | awk '{print \$1}' | grep -q a"
done
if [ "${ENABLE_SCANNER:-no}" = yes ]; then
  check "the scanner user has no login shell" test "$(getent passwd scanner | cut -d: -f7)" = /usr/sbin/nologin
  check "the weekly scan is scheduled" systemctl is-enabled hermes-scanner.timer
  check "the scanner's network is closed outside a refresh" sudo sh -c 'iptables -w -S HERMES-SCANNER | tail -n 1 | grep -q -- "-j REJECT"'
  check "the scanner holds no GitHub or Claude credentials" empty sudo find /var/lib/hermes-scanner /etc/hermes-scanner -name '*.pem' -o -name '.credentials.json' -o -name '.env'
else check "the scanner is not installed (ENABLE_SCANNER=no)" test ! -e /usr/local/lib/hermes-scanner; fi
if [ "${ENABLE_SECURITY:-no}" = yes ]; then
  sec=/usr/local/lib/hermes-security-tools; prof="/home/$u/.hermes/profiles/security"
  check "the security tool server is root's and $u cannot change it" sudo sh -c "[ \"\$(stat -c %U $sec/security_tools.py)\" = root ] && ! sudo -u $u test -w $sec/security_tools.py"
  check "the running code matches the pinned sums" sudo python3 -I -c "import sys; sys.path.insert(0, '$sec'); import hermes_guard; hermes_guard.check_pinned('$sec', '/etc/hermes-security/pinned.sha256')"
  check "the policy file is valid" sudo python3 -I -c "import sys; sys.path.insert(0, '$sec'); import hermes_guard; hermes_guard.load_policy('/etc/hermes-security/policy.json')"
  check "the audit log is append-only" sudo sh -c "lsattr /var/log/hermes-security/audit.log | awk '{print \$1}' | grep -q a"
  check "$u cannot rewrite the audit log" sudo sh -c "! sudo -u $u sh -c ': > /var/log/hermes-security/audit.log'"
  check "the security profile exists" sudo test -f "$prof/config.yaml"
  check "the security profile has the owner's allow-list" sudo grep -q '^TELEGRAM_ALLOWED_USERS=.' "$prof/.env"
  check "a stranger's message to the security bot is ignored" sudo grep -qx 'unauthorized_dm_behavior: ignore' "$prof/config.yaml"
  check "the security bot sends no link previews" sudo grep -Eqx ' +disable_link_previews: true' "$prof/config.yaml"
  check "the security profile has no write-capable toolset" sudo sh -c "! grep -E '^  (cli|telegram|cron): .*(terminal|file|code_execution|web)' $prof/config.yaml"
  check "the daily scan is scheduled" sh -c "systemctl cat hermes-scanner.timer | grep -q '^OnCalendar=\*-\*-\* 05:00'"
  check "the scanner can reach the feed hosts only through its refresh" sudo sh -c 'grep -q "^SCAN_FEEDS=yes" /etc/hermes-scanner/security.env'
else check "the security bot is not installed (ENABLE_SECURITY=no)" test ! -e /usr/local/lib/hermes-security-tools; fi
if [ "${SECURITY_POSTURE:-no}" = yes ]; then
  pl=/usr/local/lib/hermes-posture
  check "the posture user has no login shell" test "$(getent passwd posture | cut -d: -f7)" = /usr/sbin/nologin
  check "the posture code is root's and the posture user cannot change it" sudo sh -c "[ \"\$(stat -c %U $pl/posture_run.py)\" = root ] && ! sudo -u posture test -w $pl/posture_run.py && ! sudo -u posture test -w /etc/hermes-posture/aws-config"
  check "Prowler is installed" sudo -u posture env HOME=/var/lib/hermes-posture/work "$pl/venv/bin/prowler" --version
  check "the posture scan is scheduled" systemctl is-enabled hermes-posture.timer
  check "the posture user's network is closed outside a scan" sudo sh -c 'iptables -w -S HERMES-POSTURE | tail -n 1 | grep -q -- "-j REJECT"'
  check "the posture user holds only the runner's key" sudo sh -c "! grep -q 'aws_session_token' /etc/hermes-posture/credentials && [ \"\$(stat -c %a /etc/hermes-posture/credentials)\" = 640 ]"
  check "$u can read the posture result folder and cannot write it" sudo sh -c "sudo -u $u test -r /var/lib/hermes-posture/results && ! sudo -u $u test -w /var/lib/hermes-posture/results"
else check "the AWS posture scan is not installed (SECURITY_POSTURE=no)" test ! -e /usr/local/lib/hermes-posture; fi
bin="/home/$u/.local/bin"
[ -z "${CLAUDE_VERSION:-}" ] || check "Claude Code is $CLAUDE_VERSION" sudo -u "$u" sh -c "$bin/claude --version | grep -q '^$CLAUDE_VERSION '"
[ -z "${CLAUDE_VERSION:-}" ] || check "Claude Code does not update itself" sudo grep -q '"DISABLE_AUTOUPDATER": *"1"' "${CLAUDE_BOTS_DIR:?}/settings.json"
# A tag or a short SHA names the same commit; rev-parse turns either into the full one.
hgit() { sudo -u "$u" git -C "/home/$u/.hermes/hermes-agent" rev-parse --verify -q "$1"; }
[ -z "${HERMES_COMMIT:-}" ] || check "Hermes is at ${HERMES_COMMIT:0:12}" \
  test "$(hgit HEAD)" = "$(hgit "${HERMES_COMMIT}^{commit}" || echo unknown)"
# cloud-init-hotplugd belongs to the provider's image, not to this install, and it fails now and then on a
# first boot (a drill hit it once in eleven runs); a unit of ours failing must still show.
# A systemctl that cannot run fails the check; only a successful, empty list passes.
failed_units() { local out; out="$(systemctl --failed --no-legend --plain)" || return 1; printf '%s\n' "$out" | awk 'NF {print $1}' | grep -vx 'cloud-init-hotplugd.service' || true; }
check "no unit has failed" empty failed_units
# A failed unit's name, so a failure says what broke (journalctl -u <unit> shows why).
for f in $(failed_units); do echo "      failed: $f"; done
exit "$fail"
