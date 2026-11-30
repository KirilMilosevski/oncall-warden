#!/usr/bin/env bash
# Installs the security scanner: the `scanner` user, the four pinned tools, the weekly timer and the closed network.
# Run as root on the server after copying generic/ to SCANNER_SRC. Needs the coder set up first (its mirrors) and
# the notes gate (the vault). Safe to run again.
#   sudo [CONVERGE=yes] SCANNER_SRC=<dir> NOTES_BOT_USER=<bots user> bash scanner-setup.sh <telegram-chat-id> <timezone> <repo-name>...
# <repo-name> is the name part of each CODER_REPOS entry, as the mirror folder is named (without .git).
# shellcheck disable=SC2034  # converge is read by ensure_job in cron-job.sh
set -euo pipefail
OSV_VERSION=2.7.1
TRIVY_VERSION=0.76.2
GITLEAKS_VERSION=8.30.1
SEMGREP_VERSION=1.186.0
chat="${1:?telegram chat id}"; tz="${2:?timezone}"; shift 2
: "${SCANNER_SRC:?}" "${NOTES_BOT_USER:?}"
[[ "$chat" =~ ^-?[0-9]+$ && "$tz" =~ ^[A-Za-z0-9_/+-]+$ && "$NOTES_BOT_USER" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad chat id, timezone or user" >&2; exit 2; }
[ "$#" -gt 0 ] || { echo "name at least one repo" >&2; exit 2; }
for repo in "$@"; do [[ "$repo" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "bad repo name: $repo" >&2; exit 2; }; done
repos="$(IFS=,; echo "$*")"
mirrors=/srv/hermes-coder/mirrors; state=/var/lib/hermes-scanner; lib=/usr/local/lib/hermes-scanner; etc=/etc/hermes-scanner
inbox=/srv/hermes-notes/inbox/scanner
[ -d "$mirrors" ] || { echo "no $mirrors: set up the coder first (docs/setup/15-coder.md)" >&2; exit 1; }
[ -d /srv/hermes-notes/inbox ] || { echo "no notes inbox: run notes-setup.sh first" >&2; exit 1; }
for repo in "$@"; do [ -d "$mirrors/$repo.git" ] || echo "note: no mirror for $repo yet; its scan will report a problem until one exists" >&2; done

case "$(uname -m)" in
  x86_64) arch=amd64; trivy_arch=64bit; gitleaks_arch=x64
          osv_sha=fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8
          trivy_sha=bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf
          gitleaks_sha=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  aarch64) arch=arm64; trivy_arch=ARM64; gitleaks_arch=arm64
          osv_sha=983d22fbad9724514e3fcc6acc83b5fa64c5ffa6b0d9f510028f22c1b223ff81
          trivy_sha=ab9d51f86e6a5fb936f605faff6b593ac51bc378fff4d3e8b9d58358b9c367c3
          gitleaks_sha=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
  *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;;
esac

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
# fetch <url> <sha256> <file>: the download is checked against the sum pinned here before anything uses it.
fetch() { curl -fsSL --retry 3 -o "$tmp/$3" "$1"; echo "$2  $tmp/$3" | sha256sum -c --quiet; }

if ! /usr/local/bin/osv-scanner --version 2>/dev/null | grep -q "version: $OSV_VERSION\$"; then
  fetch "https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_${arch}" "$osv_sha" osv
  install -m 755 "$tmp/osv" /usr/local/bin/osv-scanner
fi
if ! /usr/local/bin/trivy --version 2>/dev/null | grep -q "^Version: $TRIVY_VERSION\$"; then
  fetch "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-${trivy_arch}.tar.gz" "$trivy_sha" trivy.tgz
  tar -xzf "$tmp/trivy.tgz" -C "$tmp" trivy
  install -m 755 "$tmp/trivy" /usr/local/bin/trivy
fi
if ! /usr/local/bin/gitleaks version 2>/dev/null | grep -qx "$GITLEAKS_VERSION"; then
  fetch "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${gitleaks_arch}.tar.gz" "$gitleaks_sha" gitleaks.tgz
  tar -xzf "$tmp/gitleaks.tgz" -C "$tmp" gitleaks
  install -m 755 "$tmp/gitleaks" /usr/local/bin/gitleaks
fi

install -d -m 755 "$lib"
if ! "$lib/venv/bin/semgrep" --version 2>/dev/null | grep -qx "$SEMGREP_VERSION"; then
  command -v python3 >/dev/null && python3 -c 'import venv, ensurepip' 2>/dev/null || apt-get install -y -q python3-venv >/dev/null
  rm -rf "$lib/venv"; python3 -m venv "$lib/venv"
  # Every package and every file hash is pinned in the lock file, so pip refuses anything that differs.
  "$lib/venv/bin/pip" install -q --require-hashes --no-cache-dir -r "$SCANNER_SRC/scanner/semgrep-requirements.txt"
fi
echo "tools: $(/usr/local/bin/osv-scanner --version | head -n1), trivy $(/usr/local/bin/trivy --version | head -n1), gitleaks $(/usr/local/bin/gitleaks version), semgrep $("$lib/venv/bin/semgrep" --version)"

id scanner >/dev/null 2>&1 || useradd --system --home-dir "$state" --shell /usr/sbin/nologin scanner
# Root makes only the top folder, inside root's own /var/lib. Everything below belongs to a user that can swap an
# entry for a link, so that user makes it: root would follow the link.
install -d -m 711 -o scanner -g scanner "$state"
scanner_as() { sudo -u scanner "$@"; }
scanner_as install -d -m 711 "$state/results"
scanner_as install -d -m 700 "$state/work" "$state/home" "$state/cache"
scanner_as install -d -m 750 "$state/results/gate" "$state/results/chief"
# Each reader sees only its own folder, and any file the scanner makes there inherits the entry: the coder gate
# reads the findings it makes cards from, the chief's user reads the summary. install -d resets the ACL mask, so
# the entries are set again on every run.
gate_user=coder-gate
id "$gate_user" >/dev/null 2>&1 && { scanner_as setfacl -m "u:$gate_user:rx" "$state/results/gate"; scanner_as setfacl -d -m "u:$gate_user:r" "$state/results/gate"; }
scanner_as setfacl -m "u:$NOTES_BOT_USER:rx" "$state/results/chief"; scanner_as setfacl -d -m "u:$NOTES_BOT_USER:r" "$state/results/chief"
# The mirrors are the coder gate's; the scanner may only read them, including what the gate fetches later. The gate
# sets that itself, in the mirrors' group: a chmod or ACL change by a user outside it clears the setgid bit.
gate_in_runner() { sudo -u "$gate_user" -g claude-runner "$@"; }
gate_in_runner setfacl -R -m u:scanner:rX "$mirrors"; gate_in_runner setfacl -R -d -m u:scanner:rX "$mirrors"
# The scanner's own inbox in the note gate: it can write notes there and nowhere else in the vault.
sudo -u notes-gate install -d -m 755 "$inbox"
sudo -u notes-gate setfacl -m u:scanner:rwx "$inbox"

install -d -m 755 "$lib"
install -m 644 "$SCANNER_SRC/scanner/scan.py" "$SCANNER_SRC/scanner/scan_findings.py" "$SCANNER_SRC/scanner/scan_feeds.py" "$SCANNER_SRC/scanner/rules.yml" \
  "$SCANNER_SRC/lib/hermes_mask.py" "$SCANNER_SRC/lib/hermes_msg.py" "$lib/"
install -m 755 "$SCANNER_SRC/scanner/scanner-egress.sh" /usr/local/sbin/hermes-scanner-egress
install -d -m 750 -o root -g scanner "$etc"
printf 'SCAN_REPOS=%s\nSCAN_NOTES_INBOX=%s\n' "$repos" "$inbox" | install -m 640 -o root -g scanner /dev/stdin "$etc/scanner.env"
# The owner's list of accepted findings: root writes it, the scanner only reads it.
[ -e "$etc/ignore.txt" ] || printf '# <repo> <id> <reason>. Add a line with: sudo hermes-scanner-ignore <repo> <id> <reason>\n' | install -m 640 -o root -g scanner /dev/stdin "$etc/ignore.txt"
cat >/usr/local/sbin/hermes-scanner-ignore <<'WRAP'
#!/usr/bin/env bash
# Accepts a finding from the last scan, with a reason: hermes-scanner-ignore <repo> <id> <reason...>
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
set -a; . /etc/hermes-scanner/scanner.env; set +a
exec python3 /usr/local/lib/hermes-scanner/scan.py ignore "$@"
WRAP
chmod 755 /usr/local/sbin/hermes-scanner-ignore

for unit in hermes-scanner-egress.service hermes-scanner-refresh.service hermes-scanner-scan.service hermes-scanner.timer; do
  install -m 644 "$SCANNER_SRC/services/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable -q hermes-scanner-egress.service hermes-scanner.timer
systemctl start hermes-scanner-egress.service
systemctl start hermes-scanner.timer

# The weekly post to the chief's chat: a script-only job, no model.
home="$(getent passwd "$NOTES_BOT_USER" | cut -d: -f6)"
[ -d "$home/.hermes" ] || { echo "no default profile for $NOTES_BOT_USER" >&2; exit 1; }
# shellcheck source=owner-put.sh
. "$SCANNER_SRC/bootstrap/owner-put.sh"
sudo -u "$NOTES_BOT_USER" install -d -m 700 "$home/.hermes/scripts"
for f in "$SCANNER_SRC/scripts/chief-scan.py" "$SCANNER_SRC/lib/hermes_msg.py"; do put_as "$NOTES_BOT_USER" 600 "$home/.hermes/scripts/${f##*/}" <"$f"; done
hermes_as() { sudo -u "$NOTES_BOT_USER" -H bash -lc "cd ~ && $(printf '%q ' "$@") </dev/null"; }
# shellcheck source=cron-job.sh
. "$SCANNER_SRC/bootstrap/cron-job.sh"
converge="${CONVERGE:-no}"  # CONVERGE=yes sets an existing job to this release's schedule
ensure_job scan-report "30 9 * * 1" --no-agent --script chief-scan.py
echo "scanner installed for: $repos"
