#!/usr/bin/env bash
# The rebuild drill's check of the guardrails on chief's tool servers, run as root on the drill server after the
# install: the vault search is run the way the gateway runs it (a stdio child inside the gateway unit's own
# sandbox), and every tool server is checked for its policy, pinned code and append-only log.
#   sudo bash drill-guard.sh <folder holding lib/ and security/mcp_stdio_call.py>
set -euo pipefail
src="${1:?folder with lib/ and security/mcp_stdio_call.py}"
fail() { echo "GUARD DRILL FAILED: $*" >&2; exit 1; }
ok() { echo "PASS  $*"; }
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
chmod 755 "$work"; install -m 644 "$src/security/mcp_stdio_call.py" "$work/mcp_stdio_call.py"

for svc in aws-tools github-tools vault-tools; do
  lib=/usr/local/lib/hermes-$svc; etc=/etc/hermes-$svc; log=/var/log/hermes-guard/$svc.log
  [ -d "$lib" ] || continue
  python3 -I -c "import sys; sys.path.insert(0, '$lib'); import hermes_guard as g; g.load_policy('$etc/policy.json'); g.check_pinned('$lib', '$etc/pinned.sha256')" \
    || fail "$svc: the policy or the pinned code is not valid"
  lsattr "$log" | awk '{print $1}' | grep -q a || fail "$svc: the audit log is not append-only"
  ok "$svc has a valid policy, pinned code and an append-only audit log"
done

[ -d /usr/local/lib/hermes-vault-tools ] || { echo "GUARD DRILL PASSED (the vault search is not installed)"; exit 0; }
lib=/usr/local/lib/hermes-vault-tools; etc=/etc/hermes-vault-tools; log=/var/log/hermes-guard/vault-tools.log
gw="$(systemctl list-unit-files 'hermes-gateway-*.service' --no-legend | awk 'NR==1 {print $1}')"
[ -n "$gw" ] || fail "no gateway unit"
rw="$(systemctl show "$gw" -p ReadWritePaths --value)"
call() { systemd-run --quiet --pipe --wait -p User=bots -p ProtectSystem=strict -p ProtectHome=read-only -p "ReadWritePaths=$rw" \
  python3 "$work/mcp_stdio_call.py" "$@"; }
server=("$lib/venv/bin/python" -I "$lib/vault_tools.py")

before="$(grep -c '"outcome": "ok"' "$log" || true)"
call call vault_search '{"query": "dev-api-5xx"}' -- "${server[@]}" >"$work/search.json" || { cat "$work/search.json" >&2; fail "the vault search did not answer inside the gateway's sandbox"; }
[ "$(grep -c '"outcome": "ok"' "$log" || true)" -gt "$before" ] || fail "the search left no audit line (the sandbox cannot write the log?)"
ok "the vault search answers inside the gateway's sandbox and leaves one audit line"

mv "$etc/policy.json" "$work/policy.json"
if call call vault_search '{"query": "dev-api-5xx"}' -- "${server[@]}" >"$work/denied.json" 2>&1; then
  mv "$work/policy.json" "$etc/policy.json"; fail "the vault search answered with no policy file"
fi
mv "$work/policy.json" "$etc/policy.json"
grep -q "every call is refused\|refusing to start" "$work/denied.json" || { cat "$work/denied.json" >&2; fail "no policy file did not refuse for the right reason"; }
ok "with no policy file the vault search refuses"

cp "$lib/vault_tools.py" "$work/vault_tools.py.good"; printf '\n# tampered\n' >>"$lib/vault_tools.py"
if call list -- "${server[@]}" >"$work/tampered.json" 2>&1; then cp "$work/vault_tools.py.good" "$lib/vault_tools.py"; fail "a changed vault tool still started"; fi
cp "$work/vault_tools.py.good" "$lib/vault_tools.py"
call list -- "${server[@]}" >/dev/null 2>&1 || fail "the restored vault tool does not start"
ok "a changed vault tool refuses to start, and the restored one starts"

! sudo -u bots sh -c ": > $log" 2>/dev/null || fail "the bots user could truncate the vault audit log"
ok "the bots user cannot rewrite the audit log"
echo "GUARD DRILL PASSED"
