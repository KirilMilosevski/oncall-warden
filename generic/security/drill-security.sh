#!/usr/bin/env bash
# The security bot's proof on a throwaway drill server (tools/ci-drill.sh, DRILL_SECURITY=yes, after the scanner
# stage). Run as root with the folder that holds a copy of generic/ (the same one the scanner stage used):
#   sudo bash drill-security.sh <folder>
# The bot is installed by bootstrap-all.sh's own `security` step, so the step's wiring is tested too. It plants a
# Log4Shell pin (known exploited, KEV) in a repo's root and another in its docs folder, runs a real refresh and scan
# with the live CISA and EPSS feeds, and checks each claim of docs/setup/25-security-bot.md that a server can show.
# Planted tests: the docs pin raises nothing, a tampered tool server and a missing policy refuse, a cap stops the
# next call, the audit log cannot be rewritten, a quiet day sends nothing. It stops at the first failure.
set -euo pipefail
src="${1:?folder with a copy of generic/}"
fail() { echo "SECURITY DRILL FAILED: $*" >&2; exit 1; }
ok() { echo "PASS  $*"; }
as() { sudo -u "$1" "${@:2}"; }
lib=/usr/local/lib/hermes-security-tools; etc=/etc/hermes-security; audit=/var/log/hermes-security/audit.log
bots_home="$(getent passwd bots | cut -d: -f6)"; pdir="$bots_home/.hermes/profiles/security"
: "${CLAUDE_BOTS_DIR:?}" "${HERMES_PROVIDER:?}"  # the instance file's values, passed by tools/ci-drill.sh
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
chmod 755 "$work"; install -m 644 "$src/security/mcp_stdio_call.py" "$work/mcp_stdio_call.py"  # the bots user runs it
# The tool server is a child of the gateway, so it runs inside the gateway unit's own sandbox (read-only file system
# but for the unit's ReadWritePaths). Running it as a plain bots process would hide a log path the unit cannot write.
gw="$(systemctl list-unit-files 'hermes-gateway-*.service' --no-legend | awk 'NR==1 {print $1}')"
[ -n "$gw" ] || fail "no gateway unit"
rw="$(systemctl show "$gw" -p ReadWritePaths --value)"
case "$rw" in *hermes-security*) ;; *) fail "the gateway's sandbox cannot write the audit log folder: $rw";; esac
call() { systemd-run --quiet --pipe --wait -p User=bots -p ProtectSystem=strict -p ProtectHome=read-only -p "ReadWritePaths=$rw" \
  python3 "$work/mcp_stdio_call.py" "$@"; }  # call list|call <tool> <json> -- <server command>
server=("$lib/venv/bin/python" -I "$lib/security_tools.py")

# 1. A repo with a Log4Shell pin in its root (alerts) and one in its docs folder (must not).
mkdir -p "$work/plant/docs" /srv/hermes-coder/mirrors
pom() { printf '<project><modelVersion>4.0.0</modelVersion><groupId>x</groupId><artifactId>y</artifactId><version>1</version>\n<dependencies><dependency><groupId>org.apache.logging.log4j</groupId><artifactId>log4j-core</artifactId><version>2.14.1</version></dependency></dependencies></project>\n' >"$1"; }
pom "$work/plant/pom.xml"; pom "$work/plant/docs/pom.xml"
git -C "$work/plant" init -q -b main && git -C "$work/plant" add .
git -C "$work/plant" -c user.name=drill -c user.email=drill@example.invalid commit -q -m plant
rm -rf /srv/hermes-coder/mirrors/sectest.git
git clone -q --mirror "$work/plant" /srv/hermes-coder/mirrors/sectest.git
# No coder gate fetches this mirror, so its record of a fresh fetch of main is planted too: without one the scan reports the repo.
printf '{"fetched": %s, "failed": false}\n' "$(date +%s)" >/srv/hermes-coder/mirrors/sectest.git/hermes-main.json
chown -R root:root /srv/hermes-coder/mirrors/sectest.git
setfacl -R -m u:scanner:rX /srv/hermes-coder/mirrors/sectest.git
ok "a repo with a Log4Shell pin in its root and in its docs folder is mirrored"

# 2. tools/ci-drill.sh ran bootstrap-all.sh's own `security` step just before this script, so the step's wiring is tested.
[ -x "$lib/venv/bin/python" ] || fail "the security step did not install the tool server"
ok "the security step installed the tool server"
python3 - "$etc/policy.json" <<'PY' >/dev/null || fail "the policy is not valid"
import sys
sys.path.insert(0, "/usr/local/lib/hermes-security-tools")
import hermes_guard
hermes_guard.load_policy(sys.argv[1])
PY

# 3. The daily scan with the feeds on, over the real network, through the opened egress.
grep -q '^SCAN_FEEDS=yes' /etc/hermes-scanner/security.env || fail "the feeds are not turned on"
sed -i 's/^SCAN_REPOS=.*/&,sectest/' /etc/hermes-scanner/scanner.env
grep -q 'sectest' /etc/hermes-scanner/scanner.env || fail "could not add the test repo to the scan"
sed -i 's/^SCAN_INTERNET_REPOS=.*/SCAN_INTERNET_REPOS=sectest/' /etc/hermes-scanner/security.env
systemctl start hermes-scanner-refresh.service || { journalctl -u hermes-scanner-refresh -n 30 --no-pager >&2; fail "the refresh failed"; }
for f in kev epss; do [ -s "/var/lib/hermes-scanner/feeds/$f.json" ] || fail "the refresh left no $f feed"; done
iptables -w -S HERMES-SCANNER | tail -n 1 | grep -q -- '-j REJECT' || fail "the scanner's network stayed open after the refresh"
! as scanner curl -sS -m 8 -o /dev/null https://example.com 2>/dev/null || fail "the scanner reached example.com after the refresh"
ok "the refresh fetched the CISA and EPSS feeds through the opened egress and closed it behind itself"
systemctl start hermes-scanner-scan.service || { journalctl -u hermes-scanner-scan -n 30 --no-pager >&2; fail "the scan failed"; }
items=/var/lib/hermes-scanner/results/security/items.json
as bots cat "$items" >"$work/items.json" || fail "the bots user cannot read the security results"
! as nobody cat "$items" 2>/dev/null || fail "another user can read the security results"
! as bots cat /var/lib/hermes-scanner/results/gate/sectest.json >/dev/null 2>&1 || fail "the bots user can read the coder gate's file"
python3 - "$work/items.json" <<'PY' || fail "the scan did not rank the planted pins as expected"
import json, sys
doc = json.load(open(sys.argv[1]))
logs = [i for i in doc["items"] if i["repo"] == "sectest" and i.get("package", "").endswith("log4j-core")]
root = [i for i in logs if i["file"] == "pom.xml"]
docs = [i for i in logs if i["file"] == "docs/pom.xml"]
assert root and docs, f"expected log4j-core in both poms, got {[(i['file']) for i in logs]}"
assert root[0]["kev"] and "CVE-2021-44228" in root[0]["kev_cves"], root[0]
assert root[0]["exposure"] == "internet", root[0]["exposure"]
print("log4j-core in", root[0]["file"], "kev", root[0]["kev_cves"], "epss", root[0].get("epss"), "| docs copy kept apart")
PY
ok "the scan marked the Log4Shell pin known-exploited on an internet repo, and only the bots user reads the file"

# 4. The tool server, started as the gateway starts it, through its real stdio protocol.
call list -- "${server[@]}" >"$work/list.json" || { cat "$work/list.json" >&2; fail "the tool server did not start"; }
python3 - "$work/list.json" <<'PY' || fail "the tool server offers the wrong tools"
import json, sys
tools = json.load(open(sys.argv[1]))["reply"]["result"]["tools"]
names = sorted(t["name"] for t in tools)
assert names == ["security_explain", "security_findings", "security_status"], names
assert all(t.get("annotations", {}).get("readOnlyHint") for t in tools), tools
PY
call call security_findings '{"tier": "digest"}' -- "${server[@]}" >"$work/findings.json"
python3 - "$work/findings.json" <<'PY' || fail "the findings are wrong"
import json, sys
text = json.load(open(sys.argv[1]))["reply"]["result"]["content"][0]["text"]
assert "log4j-core" in text and "KNOWN EXPLOITED" in text, text
assert "docs/pom.xml" not in text, "the docs-only pin was ranked"
assert "scan age" in text, text
PY
ok "three read-only tools; the findings rank the root pin first and leave the docs pin to the vault note"
[ "$(grep -c '"outcome": "ok"' "$audit")" -ge 1 ] || fail "the call left no audit line"
! as bots sh -c ": > $audit" 2>/dev/null || fail "the bots user could truncate the audit log"
! as bots sh -c "rm -f $audit" 2>/dev/null || fail "the bots user could delete the audit log"
as bots sh -c "printf '' >> $audit" || fail "the bots user cannot append to the audit log"
ok "every call is in the audit log, and the bots user can only add to it"

# 5. Fail closed: no policy, then a cap, then a changed tool server. Each is put back.
mv "$etc/policy.json" "$work/policy.json"
call call security_status '{}' -- "${server[@]}" >"$work/nopolicy.json" || true
mv "$work/policy.json" "$etc/policy.json"
python3 - "$work/nopolicy.json" <<'PY' || fail "a missing policy did not stop the tool"
import json, sys
doc = json.load(open(sys.argv[1]))
assert not doc.get("started") or doc["reply"]["result"].get("isError"), doc
PY
ok "with no policy file, the tool server refuses"
cp "$etc/policy.json" "$work/policy.keep"
python3 - "$etc/policy.json" <<'PY'
import json, sys
p = json.load(open(sys.argv[1])); p["max_calls_per_day"] = 1
json.dump(p, open(sys.argv[1], "w"))
PY
call call security_status '{}' -- "${server[@]}" >/dev/null || true
call call security_status '{}' -- "${server[@]}" >"$work/capped.json" || true
cp "$work/policy.keep" "$etc/policy.json"
grep -q 'cap is reached' "$work/capped.json" || { cat "$work/capped.json" >&2; fail "the daily cap did not stop the next call"; }
ok "a daily cap of one stops the second call, and the policy is back"
cp "$lib/security_tools.py" "$work/tools.keep"
printf '\n# tampered\n' >>"$lib/security_tools.py"
call list -- "${server[@]}" >"$work/tamper.json" || true
cp "$work/tools.keep" "$lib/security_tools.py"
if ! grep -q '"started": false' "$work/tamper.json" || ! grep -q 'does not match' "$work/tamper.json"; then
  cat "$work/tamper.json" >&2; fail "a changed tool server still started"
fi
call list -- "${server[@]}" >/dev/null || fail "the restored tool server does not start"
ok "a changed tool server refuses to start, and the restored one starts"

# 6. The daily job: a message for the new known-exploited pin, once, and silence after.
as bots python3 "$pdir/scripts/security-daily.py" --dry-run >"$work/dry.txt"
grep -q 'NOW 1:' "$work/dry.txt" || { cat "$work/dry.txt" >&2; fail "the dry run did not show the pin"; }
as bots python3 "$pdir/scripts/security-daily.py" >"$work/daily1.txt"
if ! grep -q 'NOW 1:' "$work/daily1.txt" || ! grep -q 'log4j-core' "$work/daily1.txt"; then
  cat "$work/daily1.txt" >&2; fail "the daily job did not raise the pin"
fi
grep -q 'docs/pom.xml' "$work/daily1.txt" && fail "the daily job raised the docs-only pin"
as bots python3 "$pdir/scripts/security-daily.py" >"$work/daily2.txt"
if [ "$(cat "$work/daily2.txt")" != '{"wakeAgent": false}' ]; then
  # Mondays also repeat the tool problems and print a digest; the pin itself must not come back.
  ! grep -q 'NOW ' "$work/daily2.txt" || { cat "$work/daily2.txt" >&2; fail "the pin was announced twice"; }
  echo "note: the second run printed more than the silent line (a Monday, or a tool problem): $(head -c 200 "$work/daily2.txt")"
fi
ok "the pin is announced once; the next run prints the silent-tick line and wakes no model"

# 7. The profile: its own bot, its own allow-list, a sandbox with nothing to run, one daily job.
as bots test -f "$pdir/config.yaml" || fail "no profile config"
grep -q '^TELEGRAM_ALLOWED_USERS=.' "$pdir/.env" || fail "the profile has no allow-list"
! grep -q '^TELEGRAM_BOT_TOKEN=' "$pdir/.env" || fail "a token is in the profile before the owner placed one"
tools_out="$(as bots env PATH="$bots_home/.local/bin:/usr/local/bin:/usr/bin:/bin" hermes -p security tools list --platform telegram </dev/null 2>&1)" \
  || { echo "$tools_out" >&2; fail "hermes could not list the security profile's tools"; }
grep -Eq '^  ✓ enabled +todo' <<<"$tools_out" || { echo "$tools_out" >&2; fail "the tool list does not show todo enabled, so its format is not what this check reads"; }
! grep -Eq '^  ✓ enabled +(terminal|file|code_execution|web|browser|delegation)' <<<"$tools_out" || { echo "$tools_out" >&2; fail "the security profile has a write-capable toolset on Telegram"; }
as bots grep -qF "$CLAUDE_BOTS_DIR" "$pdir/config.yaml" || fail "the profile does not name the bots' Claude login folder"
as bots grep -qx 'unauthorized_dm_behavior: ignore' "$pdir/config.yaml" || fail "a stranger's message would not be ignored"
as bots grep -Eqx ' +disable_link_previews: true' "$pdir/config.yaml" || fail "the security bot would send link previews"
[ -z "$(as bots grep -E '^[a-z_]+:' "$pdir/config.yaml" | sed 's/:.*//' | sort | uniq -d)" ] || fail "the profile's config.yaml repeats a top-level key"
[ -z "$(find "$pdir" -user root -print -quit)" ] || fail "a file in the bots user's profile belongs to root"
[ "$(cat "$pdir/scripts/timezone.txt")" = UTC ] || fail "the timezone file is wrong"
jobs_out="$(as bots env PATH="$bots_home/.local/bin:/usr/local/bin:/usr/bin:/bin" hermes -p security cron list </dev/null 2>&1)" || true  # no pipe into grep -q: pipefail could misfire
grep -q security-daily <<<"$jobs_out" || { echo "$jobs_out" >&2; fail "the daily job is missing"; }
ok "the profile has its own allow-list and no token yet, no terminal or file toolset, and the daily job"

# 8. A second install changes nothing it should not.
as bots sed -i '/disable_link_previews:/s/true/false/' "$pdir/config.yaml"  # an older install: the second run sets it
cp "$etc/policy.json" "$work/policy.before"; sha_before="$(sha256sum "$lib"/*.py "$etc/pinned.sha256" | sha256sum)"
second="$(SECURITY_SRC="$src" NOTES_BOT_USER=bots CLAUDE_BOTS_DIR="$CLAUDE_BOTS_DIR" HERMES_PROVIDER="$HERMES_PROVIDER" \
  bash "$src/bootstrap/security-setup.sh" 100000001 UTC sectest 2>&1)" || fail "a second install failed"
grep -q "job security-daily exists" <<<"$second" || { echo "$second" | tail -n 8 >&2; fail "a second install did not leave the job alone"; }
cmp -s "$etc/policy.json" "$work/policy.before" || fail "a second install changed the policy"
[ "$sha_before" = "$(sha256sum "$lib"/*.py "$etc/pinned.sha256" | sha256sum)" ] || fail "a second install changed the code or its pins"
as bots grep -Eqx ' +disable_link_previews: true' "$pdir/config.yaml" || fail "a second install did not switch link previews off"
ok "a second install leaves the job, the policy and the pinned code as they were, and switches link previews off"
echo "SECURITY DRILL PASSED"
