#!/usr/bin/env bash
# The scanner's proof on a throwaway drill server (tools/ci-drill.sh, DRILL_SCANNER=yes). Run as root with the
# folder that holds a copy of generic/:   sudo bash drill-scanner.sh <folder>
# It plants a vulnerable package pin and a fake secret in a test repo, installs the scanner, and checks each claim
# of docs/setup/23-scanner.md that a server can show: the closed network, the refresh, the scan, who can read what,
# the masked secret, the card the coder gate would build, and the ignore list. It stops at the first failure.
set -euo pipefail
src="${1:?folder with a copy of generic/}"
fail() { echo "SCANNER DRILL FAILED: $*" >&2; exit 1; }
ok() { echo "PASS  $*"; }
as() { sudo -u "$1" "${@:2}"; }

# The fake secret is put together here, so no file in the repo holds it whole (the repo's own secret scan stays clean).
part1=wJalrXUtnFEMI; part2=/K7MDENG/bPxRfiCYzXrjk4Lm9Q
fake="$part1$part2"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
mkdir -p "$work/plant/src" /srv/hermes-coder/mirrors
chmod 711 /srv/hermes-coder
printf 'requests==2.19.0\n' >"$work/plant/requirements.txt"
printf 'FROM python:3.9\nADD . /app\n' >"$work/plant/Dockerfile"
printf 'AWS_SECRET = "%s"\n\ndef run(cmd):\n    return eval(cmd)\n' "$fake" >"$work/plant/src/app.py"
git -C "$work/plant" init -q -b main
git -C "$work/plant" add .
git -C "$work/plant" -c user.name=drill -c user.email=drill@example.invalid commit -q -m "plant"
rm -rf /srv/hermes-coder/mirrors/scantest.git
git clone -q --mirror "$work/plant" /srv/hermes-coder/mirrors/scantest.git
# No coder gate fetches this mirror, so its record of a fresh fetch of main is planted too: without one the scan reports the repo.
printf '{"fetched": %s, "failed": false}\n' "$(date +%s)" >/srv/hermes-coder/mirrors/scantest.git/hermes-main.json
chown -R root:root /srv/hermes-coder/mirrors; chmod 2750 /srv/hermes-coder/mirrors
ok "a test repo with a vulnerable pin and a fake secret is mirrored"

SCANNER_SRC="$src" NOTES_BOT_USER=bots bash "$src/bootstrap/scanner-setup.sh" 100000001 UTC scantest
ok "scanner-setup.sh ran"
second="$(SCANNER_SRC="$src" NOTES_BOT_USER=bots bash "$src/bootstrap/scanner-setup.sh" 100000001 UTC scantest 2>&1 | tail -n 3)"
grep -q "job scan-report exists" <<<"$second" || fail "a second setup run did not leave the job alone: $second"
ok "a second setup run changes nothing it should not"

# The network. Closed first: nothing leaves, and only the scanner user is affected.
blocked() { ! as scanner curl -sS -m 8 -o /dev/null "$1" 2>/dev/null; }
blocked https://example.com || fail "the scanner reached example.com while closed"
blocked https://osv-vulnerabilities.storage.googleapis.com/ || fail "the scanner reached the database host while closed"
curl -sS -m 15 -o /dev/null https://example.com || fail "root lost its network: the rules must match the scanner user only"
ok "closed: the scanner reaches nothing, and root is unaffected"
hermes-scanner-egress open >/dev/null
code="$(as scanner curl -sS -m 15 -o /dev/null -w '%{http_code}' https://osv-vulnerabilities.storage.googleapis.com/ 2>/dev/null || true)"
[[ "$code" =~ ^[1-5][0-9][0-9]$ ]] || { hermes-scanner-egress close >/dev/null; fail "open: the database host was not reachable (code $code)"; }
blocked https://example.com || { hermes-scanner-egress close >/dev/null; fail "open: the scanner reached example.com"; }
hermes-scanner-egress close >/dev/null
ok "open: the database host answers ($code) and example.com stays blocked; closed again"

systemctl start hermes-scanner-refresh.service || { journalctl -u hermes-scanner-refresh -n 20 --no-pager >&2; fail "the refresh unit failed"; }
find /var/lib/hermes-scanner/cache -name all.zip | grep -q . || fail "the refresh left no database"
blocked https://example.com || fail "the network stayed open after the refresh"
iptables -w -S HERMES-SCANNER | tail -n 1 | grep -q -- '-j REJECT' || fail "the scanner chain does not end in REJECT after the refresh"
ok "the refresh unit downloaded the databases and closed the network behind itself"

systemctl start hermes-scanner-scan.service || { journalctl -u hermes-scanner-scan -n 30 --no-pager >&2; fail "the scan unit failed"; }
summary=/var/lib/hermes-scanner/results/chief/summary.txt
as bots cat "$summary" >"$work/summary.txt" || fail "the chief's user cannot read the summary"
cat "$work/summary.txt"
grep -q "CRITICAL secret scantest: src/app.py:1" "$work/summary.txt" || fail "the planted secret was not found"
grep -Eq "dependency scantest: requests 2\.19\.0 in requirements\.txt, [0-9]+ advisories, upgrade to [0-9.]+" "$work/summary.txt" || fail "the vulnerable pin was not found"
grep -q "config scantest: Dockerfile" "$work/summary.txt" || fail "the Dockerfile check was not found"
grep -q "eval\|python-eval" "$work/summary.txt" || fail "the code rule was not found"
ok "the scan found the secret, the vulnerable pin, a Dockerfile problem and an unsafe call, ranked"
first="$(sed -n 2p "$work/summary.txt")"
[[ "$first" == *CRITICAL* ]] || fail "the most severe finding is not first: $first"
ok "ranked: the first item is critical"

for place in /var/lib/hermes-scanner /srv/hermes-notes/inbox/scanner; do
  if grep -rqF "$fake" "$place" 2>/dev/null; then fail "the secret's value is in $place"; fi
done
journalctl -u hermes-scanner-scan --no-pager | grep -qF "$fake" && fail "the secret's value is in the journal"
ok "the secret's value is nowhere in the results, the inbox or the journal"

as bots cat /var/lib/hermes-scanner/results/gate/scantest.json >/dev/null 2>&1 && fail "the chief's user can read the coder gate's file"
as bots cat /var/lib/hermes-scanner/last.json >/dev/null 2>&1 && fail "the chief's user can read the scanner's private list"
HOME_BOTS="$(getent passwd bots | cut -d: -f6)"
as bots python3 "$HOME_BOTS/.hermes/scripts/chief-scan.py" >"$work/cron.txt"
grep -q "^Security scan " "$work/cron.txt" || fail "the chief's cron script did not print the summary"
ok "the chief's user reads the summary only; its cron script posts it"

note="$(ls /srv/hermes-notes/inbox/scanner/scan-*.md 2>/dev/null | head -n 1 || true)"
if [ -n "$note" ]; then
  [ "$(stat -c %s "$note")" -le 3500 ] || fail "the note is over the gate's size limit"
  python3 - "$src" "$note" <<'PY' || fail "the note gate's rules would hold the note back"
import sys
sys.path.insert(0, sys.argv[1] + "/notes")
import notes_gate
text = open(sys.argv[2]).read()
reasons = notes_gate.flag_reasons(text)
sys.exit(1 if reasons else 0)
PY
  ok "the note is in the notes inbox and the note gate's own rules pass it"
else
  find /srv/hermes-notes/vault -name '*.md' -newer "$summary" 2>/dev/null | grep -q . && ok "the note gate already filed the note" || fail "no note reached the notes inbox"
fi

# What the coder gate would turn the results into: its own reader, on the real file.
python3 - "$src" <<'PY' || fail "the coder gate's reader did not turn the real results into an upgrade card"
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1] + "/coder")
import scan_cards
doc, problem = scan_cards.load(Path("/var/lib/hermes-scanner/results/gate/scantest.json"), time.time())
assert not problem, problem
items = scan_cards.dependency_items(doc)
assert items and items[0]["package"] == "requests" and items[0]["target"], items
print(scan_cards.task(items[0]))
PY
ok "the coder gate's reader builds an upgrade task from the real results"

id="$(grep -Eo 'requests 2\.19\.0 .*\[[0-9a-f]{8}\]' "$work/summary.txt" | grep -Eo '[0-9a-f]{8}\]$' | tr -d ']')"
hermes-scanner-ignore scantest "$id" "drill: accepted on purpose" >/dev/null
systemctl start hermes-scanner-scan.service
grep -q "requests 2.19.0" "$summary" && fail "an ignored finding came back"
grep -Eq "[1-9][0-9]* ignored" "$summary" || fail "the ignored count is missing"
ok "an accepted finding does not come back on the next scan"

systemctl is-enabled hermes-scanner.timer >/dev/null || fail "the weekly timer is not enabled"
systemctl list-timers hermes-scanner.timer --no-pager | grep -q hermes-scanner || fail "the timer has no next run"
find /var/lib/hermes-scanner /etc/hermes-scanner \( -name '*.pem' -o -name '.credentials.json' -o -name '.env' \) | grep -q . && fail "a credential file is in the scanner's folders"
ok "the weekly timer is on, and the scanner holds no credential file"
echo "SCANNER DRILL PASSED"
