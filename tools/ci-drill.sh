#!/usr/bin/env bash
# The rebuild drill (docs/setup/19-rebuild-drill.md): a throwaway server from generic/terraform/hetzner, bootstrap-all.sh run twice to
# the claude-login gate, generic/bootstrap/install-check.sh on the result, then the server is deleted, on success or failure.
#   HCLOUD_TOKEN=<token of the CI-only Hetzner project> tools/ci-drill.sh [--cleanup]
# DRILL_UPGRADE_FROM="CLAUDE_VERSION=<old> HERMES_COMMIT=<old>" adds the life cycle: run 1 installs the old versions,
# upgrade.sh moves to the instance file's pins before run 2, and after the checks a data backup, uninstall.sh, a
# fresh run 3 and a restore must bring a marker file back.
# --cleanup only deletes every drill resource in the project and fails if any is left: the workflow's last step,
# and the command to run after a drill was stopped with Ctrl-C.
# Run from the repo root, locally or from .github/workflows/rebuild-drill.yml. It refuses a token whose project
# holds any server that is not a drill server, so a live token cannot be used by mistake.
set -euo pipefail
: "${HCLOUD_TOKEN:?set HCLOUD_TOKEN to the CI project token}"
[ -f generic/bootstrap/bootstrap-all.sh ] || { echo "run from the repo root" >&2; exit 2; }
# DRILL_SET adds or overrides instance values for one run, for example "ENABLE_GITHUB=no ENABLE_VAULT_SEARCH=no".
# Each word must be KEY=value with a plain value: the file is sourced here and on the server.
read -r -a drill_set <<<"${DRILL_SET:-}"
read -r -a upgrade_from <<<"${DRILL_UPGRADE_FROM:-}"
for kv in ${drill_set[@]+"${drill_set[@]}"} ${upgrade_from[@]+"${upgrade_from[@]}"}; do
  [[ "$kv" =~ ^[A-Z_][A-Z0-9_]*=[A-Za-z0-9_.,/*-]*$ ]] || { echo "DRILL_SET: not KEY=plain-value: $kv" >&2; exit 2; }
  grep -q "^${kv%%=*}=" instances/ci/ci.env || { echo "DRILL_SET: no such key in ci.env: ${kv%%=*}" >&2; exit 2; }
done
# DRILL_SCANNER=yes adds the security scanner stage after the checks: a planted vulnerable pin and fake secret in a
# test repo, the closed network, a refresh, a scan and the ignore list (generic/scanner/drill-scanner.sh).
# DRILL_SECURITY=yes (with DRILL_SCANNER=yes) adds the security bot stage on top of the scanner: bootstrap-all.sh's own
# `security` step, then Log4Shell pins in a root and a docs folder, the live CISA and EPSS feeds, the read-only tool
# server through its stdio protocol, the policy, cap, audit-log and pinned-code checks, and the daily job
# (generic/security/drill-security.sh).
# DRILL_POSTURE=yes (with DRILL_SECURITY=yes) adds the AWS posture scan stage: bootstrap-all.sh's own `posture` step
# (the real, hash-locked Prowler, about 1.2 GB), the user and its closed network, a replay of two saved Prowler files
# (baseline, then a new open door), the result read inside the gateway's sandbox, and the real unit run with no AWS key
# to prove the failure path (generic/security/drill-posture.sh).
# DRILL_TFVARS adds Terraform variables, for example "-var server_type=cax11 -var cloud_init_admin=false":
# an ARM server with root's key only, the shape most other providers give.
# Only these variables: the drill's own labels, protection and SSH range must stay as set below.
read -r -a drill_tfvars <<<"${DRILL_TFVARS:-}"
admin=opsadmin
for ((i = 0; i < ${#drill_tfvars[@]}; i += 2)); do
  [ "${drill_tfvars[i]}" = -var ] && [[ "${drill_tfvars[i + 1]:-}" =~ ^(server_type|location|image|cloud_init_admin)=[a-z0-9.-]+$ ]] \
    || { echo "DRILL_TFVARS takes -var server_type|location|image|cloud_init_admin=<value> only" >&2; exit 2; }
  [ "${drill_tfvars[i + 1]}" = cloud_init_admin=false ] && admin=root
done
id="ci-drill-${GITHUB_RUN_ID:-local-$(date +%s)}"
work="$(mktemp -d)"
api=https://api.hetzner.cloud/v1
# Its own Terraform folder, so the module folder keeps pointing at the live state.
export TF_DATA_DIR="$work/tfdata"
env_file="$work/drill.env"
{ cat instances/ci/ci.env; for kv in ${drill_set[@]+"${drill_set[@]}"}; do printf '%s\n' "$kv"; done; } >"$env_file"
from_env="$work/from.env"
{ cat "$env_file"; for kv in ${upgrade_from[@]+"${upgrade_from[@]}"}; do printf '%s\n' "$kv"; done; } >"$from_env"
hc() { curl -fsS --max-time 30 -H "Authorization: Bearer ${HCLOUD_TOKEN}" "$@"; }

echo "== the token's project holds drill servers only"
others="$(hc "$api/servers?per_page=50" | jq '[.servers[] | select(.labels.role != "ci-drill")] | length')"
[ "$others" = 0 ] || { echo "refusing: this project has $others server(s) that are not drill servers" >&2; exit 2; }

sweep() {  # delete every resource labelled role=ci-drill; servers go first, since a firewall in use cannot be deleted
  local kind rid left ids
  for _ in $(seq 12); do
    left=0
    for kind in servers firewalls ssh_keys; do
      # A failed list counts as "something left", so an API error is retried, never read as an empty project.
      ids="$(hc "$api/$kind?label_selector=role%3Dci-drill" | jq -r ".${kind}[].id")" || { left=1; continue; }
      for rid in $ids; do
        left=1; hc -X DELETE "$api/$kind/$rid" >/dev/null 2>&1 || true
      done
    done
    [ "$left" = 0 ] && return 0
    sleep 10
  done
  echo "drill resources are still in the project: delete them in the console" >&2; return 1
}
echo "== leftovers of a run that died are deleted"
sweep
[ "${1:-}" = --cleanup ] && { rm -rf "$work"; echo "the project holds no drill resources"; exit 0; }

ssh-keygen -q -t ed25519 -N '' -C "$id" -f "$work/key"
ip="$(curl -fsS -4 https://api.ipify.org)"
tfvars=(-var "name=$id" -var "firewall_name=$id" -var "ssh_key_name=$id" -var "ssh_public_key_file=$work/key.pub"
  -var "ssh_allowed_cidrs=[\"$ip/32\"]" -var protect=false -var 'labels={role="ci-drill"}' ${drill_tfvars[@]+"${drill_tfvars[@]}"})
tf() { c=$1; shift; terraform -chdir=generic/terraform/hetzner "$c" -no-color -input=false "$@"; }
cleanup() {
  local rc=$?
  echo "== delete the drill server"
  if tf destroy -auto-approve "${tfvars[@]}" >"$work/destroy.log" 2>&1; then tail -n 1 "$work/destroy.log"
  else cat "$work/destroy.log"; echo "destroy failed: run tools/ci-drill.sh --cleanup" >&2; rc=1; fi
  rm -rf "$work"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "== create $id (SSH from $ip only)"
tf init -backend-config="path=$work/drill.tfstate" >/dev/null
tf apply -auto-approve "${tfvars[@]}" | tail -n 4
host_ip="$(terraform -chdir=generic/terraform/hetzner output -raw ipv4)"
start=$SECONDS

# bootstrap-all.sh and rsync call `ssh drill`; this wrapper points that alias at the drill server and its key.
mkdir "$work/bin"
cat >"$work/ssh_config" <<EOF
Host drill
  HostName $host_ip
  User opsadmin
  IdentityFile $work/key
  IdentitiesOnly yes
  UserKnownHostsFile $work/known_hosts
  StrictHostKeyChecking accept-new
EOF
printf '#!/bin/sh\nexec %s -F %s "$@"\n' "$(command -v ssh)" "$work/ssh_config" >"$work/bin/ssh"
chmod +x "$work/bin/ssh"
export PATH="$work/bin:$PATH"

echo "== wait for cloud-init"
# With the cloud-init admin, opsadmin must log in (it proves cloud-init made it); without it, only root's key works
# until bootstrap-all.sh's first step. cloud-init status exits non-zero when cloud-init failed.
for _ in $(seq 30); do
  ssh -o BatchMode=yes -o ConnectTimeout=10 -o User="$admin" drill 'cloud-init status --wait >/dev/null' 2>/dev/null && break
  sleep 10
done
ssh -o BatchMode=yes -o User="$admin" drill 'cloud-init status && uname -m'

run() {  # run <n> [instance file]: bootstrap-all.sh must stop at claude-login (exit 3) with every earlier step passed
  local rc=0
  generic/bootstrap/bootstrap-all.sh drill "${2:-$env_file}" --skip tailscale,tailscale-socket --accept-subscription-terms \
    >"$work/run$1.log" 2>&1 || rc=$?
  tail -n 4 "$work/run$1.log"
  last="$(grep -E '^== [a-z-]+ \((auto|gate), ' "$work/run$1.log" | tail -n 1)"
  if [ "$rc" = 3 ] && [[ "$last" == "== claude-login "* ]]; then echo "run $1: stopped at claude-login as expected"; return; fi
  cat "$work/run$1.log"; echo "run $1: exit $rc at: $last (expected exit 3 at claude-login)" >&2; exit 1
}
echo "== bootstrap, run 1${upgrade_from[*]:+ (${upgrade_from[*]})}"; run 1 "$from_env"
if [ "${#upgrade_from[@]}" -gt 0 ]; then
  echo "== upgrade to the pins"
  generic/bootstrap/upgrade.sh drill "$env_file" >"$work/upgrade.log" 2>&1 || { cat "$work/upgrade.log"; echo "upgrade failed" >&2; exit 1; }
  grep -E '^(== |PASS|FAIL)' "$work/upgrade.log"
fi
t=$SECONDS; echo "== bootstrap, run 2 (everything again, nothing new)"; run 2
grep -qx '== changes on the server: none' "$work/run2.log" \
  || { sed -n '/^== changes on the server/,$p' "$work/run2.log"; echo "run 2 changed the server: a step is not idempotent" >&2; exit 1; }
echo "run 2 changed nothing on the server"
echo "run 2 took $((SECONDS - t)) s"
echo "== drill checks"
{ cat "$env_file"; printf '\n'; cat generic/bootstrap/install-check.sh; } | ssh -o BatchMode=yes drill 'EXPECT_GATEWAY=stopped bash -s'
echo "== guardrails on chief's tool servers (policy, pinned code, audit log, the gateway's own sandbox)"
COPYFILE_DISABLE=1 tar -C generic -cf - lib security/mcp_stdio_call.py bootstrap/drill-guard.sh \
  | ssh -o BatchMode=yes drill 'd=$(mktemp -d) && tar -C "$d" -xf - && chmod -R go-w "$d" && sudo bash "$d/bootstrap/drill-guard.sh" "$d"; rc=$?; sudo rm -rf "$d"; exit $rc'
if [ "${#upgrade_from[@]}" -gt 0 ]; then
  echo "== data backup, uninstall, run 3, restore"
  marker="drill $id $(date +%s)"
  ssh -o BatchMode=yes drill "printf '%s\n' '$marker' | sudo -u bots tee /home/bots/.hermes/drill-marker.txt >/dev/null"
  generic/bootstrap/data-backup.sh drill "$env_file" backup "$work/backup"
  archive="$(ls "$work"/backup/*.tar.gz)"
  # What fills the archive, by folder, so code or a cache that slipped in shows.
  tar -tzf "$archive" | cut -d/ -f1-4 | sort | uniq -c | sort -rn | head -n 8
  if tar -tzf "$archive" | grep -E '(^|/)\.env[^/]*$|(^|/)\.op\.env$|(^|/)auth\.json[^/]*$|/(mcp-tokens|pairing|state-snapshots|\.ssh)/|^home/[^/]+/\.hermes/(hermes-agent|installs|tools|plugins|backups|home)/|/profiles/[^/]+/(backups|home)/|claude-bots'; then
    echo "the backup holds a secret or code" >&2; exit 1
  fi
  { cat "$env_file"; printf '\n'; cat generic/bootstrap/uninstall.sh; } \
    | ssh -o BatchMode=yes drill 'bash -s -- --yes-remove "$(hostname)"'
  ! ssh -o BatchMode=yes drill 'id bots' 2>/dev/null || { echo "bots still exists after uninstall" >&2; exit 1; }
  echo "== bootstrap, run 3 (after uninstall)"; run 3
  generic/bootstrap/data-backup.sh drill "$env_file" restore "$archive"
  got="$(ssh -o BatchMode=yes drill 'sudo stat -c %U /home/bots/.hermes/drill-marker.txt && sudo cat /home/bots/.hermes/drill-marker.txt')"
  [ "$got" = "bots"$'\n'"$marker" ] || { echo "restore did not bring the marker back as bots: $got" >&2; exit 1; }
  echo "the marker came back, owned by bots"
  { cat "$env_file"; printf '\n'; cat generic/bootstrap/install-check.sh; } | ssh -o BatchMode=yes drill 'EXPECT_GATEWAY=stopped bash -s'
fi
[ "${DRILL_POSTURE:-}" != yes ] || [ "${DRILL_SECURITY:-}" = yes ] || { echo "DRILL_POSTURE=yes needs DRILL_SECURITY=yes" >&2; exit 2; }
[ "${DRILL_SECURITY:-}" != yes ] || [ "${DRILL_SCANNER:-}" = yes ] || { echo "DRILL_SECURITY=yes needs DRILL_SCANNER=yes" >&2; exit 2; }
if [ "${DRILL_SCANNER:-}" = yes ]; then
  echo "== scanner (planted vulnerable pin and fake secret, closed network, refresh, scan, ignore list)"
  COPYFILE_DISABLE=1 tar -C generic -cf - lib notes coder/scan_cards.py scanner scripts/chief-scan.py services bootstrap/scanner-setup.sh \
    | ssh -o BatchMode=yes drill 'd=$(mktemp -d) && tar -C "$d" -xf - && sudo bash "$d/scanner/drill-scanner.sh" "$d"; rc=$?; sudo rm -rf "$d"; exit $rc'
  if [ "${DRILL_SECURITY:-}" = yes ]; then
    echo "== security bot (the bootstrap step, live feeds, tool server, policy, cap, audit log, pinned code, daily job)"
    sec_env="$work/security.env"
    { cat "$env_file"; printf '\nENABLE_SCANNER=yes\nENABLE_SECURITY=yes\nSECURITY_INTERNET_REPOS=sectest\nCODER_REPOS=drill/scantest\n'; } >"$sec_env"
    others="$(generic/bootstrap/bootstrap-all.sh --list | awk '$1 != "security" {print $1}' | paste -sd, -)"
    generic/bootstrap/bootstrap-all.sh drill "$sec_env" --skip "$others" >"$work/security-step.log" 2>&1 \
      || { cat "$work/security-step.log"; echo "the security step failed" >&2; exit 1; }
    tail -n 3 "$work/security-step.log"
    # shellcheck source=/dev/null
    claude_dir="$(. "$env_file"; echo "$CLAUDE_BOTS_DIR")"
    # shellcheck source=/dev/null
    provider="$(. "$env_file"; echo "$HERMES_PROVIDER")"
    COPYFILE_DISABLE=1 tar -C generic -cf - lib security scripts/security-daily.py profiles/security vault-tools/requirements.txt bootstrap/security-setup.sh \
      | ssh -o BatchMode=yes drill "d=\$(mktemp -d) && tar -C \"\$d\" -xf - && chmod -R go-w \"\$d\" && sudo CLAUDE_BOTS_DIR='$claude_dir' HERMES_PROVIDER='$provider' bash \"\$d/security/drill-security.sh\" \"\$d\"; rc=\$?; sudo rm -rf \"\$d\"; exit \$rc"
  fi
  if [ "${DRILL_POSTURE:-}" = yes ]; then
    echo "== AWS posture scan (the bootstrap step with real Prowler, closed network, replay, sandbox read, failure path)"
    post_env="$work/posture.env"
    { cat "$sec_env"; printf '\nSECURITY_POSTURE=yes\nPOSTURE_ROLE_ARN=arn:aws:iam::000000000000:role/hermes-posture/drill-posture\nPOSTURE_REGIONS=eu-central-1\n'; } >"$post_env"
    others="$(generic/bootstrap/bootstrap-all.sh --list | awk '$1 != "posture" {print $1}' | paste -sd, -)"
    for n in 1 2; do  # twice: the second run must change nothing and not reinstall Prowler
      generic/bootstrap/bootstrap-all.sh drill "$post_env" --skip "$others" >"$work/posture-step$n.log" 2>&1 \
        || { cat "$work/posture-step$n.log"; echo "the posture step failed (run $n)" >&2; exit 1; }
    done
    tail -n 3 "$work/posture-step2.log"
    COPYFILE_DISABLE=1 tar -C generic -cf - security \
      | ssh -o BatchMode=yes drill 'd=$(mktemp -d) && tar -C "$d" -xf - && chmod -R go-w "$d" && sudo bash "$d/security/drill-posture.sh" "$d"; rc=$?; sudo rm -rf "$d"; exit $rc'
    # The earlier stages provoke failures on purpose (a refused tool server runs as a transient unit that exits non-zero,
    # a feed host that blocks the server's address fails a refresh): show them, then clear them so the check below sees
    # only what the posture stage left.
    ssh -o BatchMode=yes drill 'systemctl --failed --no-legend --plain; sudo journalctl -u hermes-scanner-refresh.service -n 6 --no-pager 2>/dev/null | cut -c1-200; sudo systemctl reset-failed' || true
    { cat "$post_env"; printf '\n'; cat generic/bootstrap/install-check.sh; } | ssh -o BatchMode=yes drill 'EXPECT_GATEWAY=stopped bash -s'
  fi
  echo "== uninstall with the scanner installed: its user, files, tools and firewall rules go"
  { cat "$env_file"; printf '\n'; cat generic/bootstrap/uninstall.sh; } \
    | ssh -o BatchMode=yes drill 'bash -s -- --yes-remove "$(hostname)"'
  ssh -o BatchMode=yes drill '! id scanner 2>/dev/null && ! sudo iptables -w -S | grep -q HERMES-SCANNER && ! sudo ip6tables -w -S | grep -q HERMES-SCANNER && [ -z "$(ls /usr/local/bin/osv-scanner /usr/local/bin/trivy /usr/local/bin/gitleaks 2>/dev/null)" ]' \
    || { echo "the scanner is not gone after uninstall" >&2; exit 1; }
  echo "the scanner is gone after uninstall"
  if [ "${DRILL_SECURITY:-}" = yes ]; then
    ssh -o BatchMode=yes drill '[ ! -e /usr/local/lib/hermes-security-tools ] && [ ! -e /etc/hermes-security ] && [ ! -e /var/log/hermes-security ]' \
      || { echo "the security bot is not gone after uninstall" >&2; exit 1; }
    echo "the security bot is gone after uninstall"
    if [ "${DRILL_POSTURE:-}" = yes ]; then
      ssh -o BatchMode=yes drill '! id posture 2>/dev/null && ! sudo iptables -w -S | grep -q HERMES-POSTURE && ! sudo ip6tables -w -S | grep -q HERMES-POSTURE && [ ! -e /var/lib/hermes-posture ] && [ ! -e /usr/local/lib/hermes-posture ] && [ ! -e /etc/hermes-posture ]' \
        || { echo "the posture scan is not gone after uninstall" >&2; exit 1; }
      echo "the posture scan is gone after uninstall"
    fi
  fi
fi
echo "DRILL PASSED in $((SECONDS - start)) s from first boot"
