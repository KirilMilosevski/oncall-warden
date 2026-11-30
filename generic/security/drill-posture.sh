#!/usr/bin/env bash
# The AWS posture scan's proof on a throwaway drill server (tools/ci-drill.sh, DRILL_POSTURE=yes, after the security
# stage). Run as root with the folder that holds a copy of generic/:
#   sudo bash drill-posture.sh <folder>
# bootstrap-all.sh's own `posture` step installed the scan just before this script (real, hash-locked Prowler), so the
# step's wiring is tested too. There is no AWS account in a drill, so the scan itself is replayed from two saved Prowler
# files (fixtures/prowler-ocsf-1.json, then -2.json with one new open door); the real unit is run once with no key to
# prove the failure path. It stops at the first failure.
set -euo pipefail
src="${1:?folder with a copy of generic/}"
fail() { echo "POSTURE DRILL FAILED: $*" >&2; exit 1; }
ok() { echo "PASS  $*"; }
pl=/usr/local/lib/hermes-posture; state=/var/lib/hermes-posture; etc=/etc/hermes-posture
bots_home="$(getent passwd bots | cut -d: -f6)"; pdir="$bots_home/.hermes/profiles/security"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
chmod 755 "$work"; install -m 644 "$src/security/fixtures/prowler-ocsf-1.json" "$src/security/fixtures/prowler-ocsf-2.json" "$work/"
as_posture() { sudo -u posture env HOME="$state/work" "$@"; }
chain_last() { iptables -w -S HERMES-POSTURE | tail -n 1; }

# 1. What the install made.
[ -x "$pl/venv/bin/prowler" ] || fail "the posture step did not install Prowler"
ok "Prowler: $(as_posture "$pl/venv/bin/prowler" --version 2>&1 | tail -n1)"
[ "$(getent passwd posture | cut -d: -f7)" = /usr/sbin/nologin ] || fail "the posture user has a login shell"
if sudo -u posture test -w "$pl/posture_run.py" || sudo -u posture test -w "$etc/aws-config" || sudo -u posture test -w "$etc/posture.env"; then
  fail "the posture user can change its own code or settings"
fi
[ "$(stat -c %a:%U:%G "$etc/credentials")" = 640:root:posture ] || fail "the credentials file is not root:posture 640"
grep -q '^role_arn = arn:aws:iam::[0-9]\{12\}:role/' "$etc/aws-config" || fail "aws-config has no role"
ok "the posture user has no shell, cannot change its code or settings, and its settings point at a role"
systemctl is-enabled hermes-posture.timer >/dev/null || fail "the timer is not enabled"
systemctl is-active hermes-posture-egress.service >/dev/null || fail "the egress rules are not loaded"
[[ "$(chain_last)" == *"-j REJECT"* ]] || fail "the posture network is not closed at rest: $(chain_last)"
ok "the nightly timer is on and the network is closed at rest"

# Every check id the daily run asks for must exist in this Prowler version, or every daily run would fail.
as_posture "$pl/venv/bin/prowler" aws --list-checks >"$work/checks.txt" 2>&1 || true
missing=""
for c in $(sudo -u posture env HOME="$state/work" "$pl/venv/bin/python" -I -c "import sys; sys.path.insert(0, '$pl'); import posture_parse as p; print(*sorted(p.HIGH_RISK))"); do
  grep -q "$c" "$work/checks.txt" || missing="$missing $c"
done
[ -z "$missing" ] || fail "this Prowler does not know the check(s):$missing"
ok "every open-door check id exists in the installed Prowler"

# 2. The network: closed, open to 443 only for the run, closed again. The AWS endpoint is any 443 host to the rule.
probe() { sudo -u posture curl -s -o /dev/null -m 12 "$1"; }
! probe https://sts.eu-central-1.amazonaws.com || fail "the closed posture user reached the internet"
/usr/local/sbin/hermes-posture-egress open >/dev/null
probe https://sts.eu-central-1.amazonaws.com || { /usr/local/sbin/hermes-posture-egress close >/dev/null; fail "the open posture user cannot reach AWS on 443"; }
! probe http://sts.eu-central-1.amazonaws.com:80 || { /usr/local/sbin/hermes-posture-egress close >/dev/null; fail "the open posture user reached port 80"; }
/usr/local/sbin/hermes-posture-egress close >/dev/null
! probe https://sts.eu-central-1.amazonaws.com || fail "the posture network stayed open after close"
ok "the posture user reaches nothing, then HTTPS only while open, then nothing again"

# 3. The replay: the first full scan is a baseline (nothing interrupts); a later new open door does.
# shellcheck disable=SC2024  # the output file is root's on purpose: the bots user only runs the job
daily() { sudo -u bots python3 "$pdir/scripts/security-daily.py" >"$1"; }
replay() { as_posture env POSTURE_ACCOUNT_ID=123456789012 "$pl/venv/bin/python" -I "$pl/posture_run.py" --from-file "$work/$1" --mode "$2" >/dev/null; }
replay prowler-ocsf-1.json full
[ -s "$state/results/posture.json" ] || fail "the replay wrote no result"
[ "$(stat -c %U "$state/results/posture.json")" = posture ] || fail "the result is not the posture user's"
python3 - "$state/results/posture.json" <<'PY' || fail "the result holds more than the checked fields"
import json, re, sys
doc = json.load(open(sys.argv[1]))
raw = open(sys.argv[1]).read()
assert doc["items"] and all(i["baseline"] for i in doc["items"]), "first scan must be a baseline"
assert not re.search(r"arn:aws|\b\d{12}\b", raw), "an ARN or account id reached the file"
PY
ok "the first full scan is stored as a baseline, with no ARN and no account number in the file"
daily "$work/daily-base.txt"
if grep -q '^NOW' "$work/daily-base.txt"; then cat "$work/daily-base.txt" >&2; fail "the baseline interrupted the owner"; fi
ok "the baseline does not interrupt (the daily job printed no NOW line)"
# The earlier stages used up today's two immediate messages (the Log4Shell pin, the planted secret): give the day back,
# keeping what was already announced, so this step tests the open door and not the cap.
sudo -u bots python3 - "$pdir/security-state.json" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state["sent"] = {}
json.dump(state, open(sys.argv[1], "w"))
PY
replay prowler-ocsf-2.json daily
daily "$work/daily-new.txt"
if ! grep -q '^NOW' "$work/daily-new.txt" || ! grep -q 'sg-0def456' "$work/daily-new.txt"; then
  cat "$work/daily-new.txt" >&2; fail "a new open door (RDP from anywhere) did not raise a NOW line"
fi
ok "a new open door after the baseline is a NOW line"
daily "$work/daily-again.txt"
! grep -q 'sg-0def456' "$work/daily-again.txt" || fail "the open door was announced twice"
ok "and it is announced once"

# 4. The bots user reads the result inside the gateway's own sandbox, and cannot write it.
gw="$(systemctl list-unit-files 'hermes-gateway-*.service' --no-legend | awk 'NR==1 {print $1}')"
rw="$(systemctl show "$gw" -p ReadWritePaths --value)"
systemd-run --quiet --pipe --wait -p User=bots -p ProtectSystem=strict -p ProtectHome=read-only -p "ReadWritePaths=$rw" \
  python3 -c "import json; json.load(open('$state/results/posture.json'))" || fail "bots cannot read the result inside the gateway's sandbox"
! sudo -u bots sh -c ": >> $state/results/posture.json" 2>/dev/null || fail "bots can write the result"
ok "bots reads the result inside the gateway's sandbox and cannot write it"

# 5. The real unit with no key: it fails, closes the network again, and keeps the last good items with a problem line.
before="$(python3 -c "import json; print(len(json.load(open('$state/results/posture.json'))['items']))")"
if timeout 900 systemctl start hermes-posture-scan.service; then fail "the scan unit passed with no AWS key"; fi
[[ "$(chain_last)" == *"-j REJECT"* ]] || fail "the network stayed open after a failed scan"
python3 - "$state/results/posture.json" "$before" <<'PY' || fail "a failed scan lost the last good items or hid the problem"
import json, sys
doc = json.load(open(sys.argv[1]))
assert len(doc["items"]) == int(sys.argv[2]), "items changed"
assert doc["errors"], "no problem recorded"
PY
daily "$work/daily-problem.txt"
grep -q 'PROBLEM' "$work/daily-problem.txt" || { cat "$work/daily-problem.txt" >&2; fail "the owner is not told the scan failed"; }
ok "with no key the unit fails, the network closes, the last good items stay and the daily job says PROBLEM"
systemctl reset-failed hermes-posture-scan.service
echo "POSTURE DRILL PASSED"
