#!/usr/bin/env bash
# Unpacks a hermes-ops release on your Mac and tells you what to run next. It changes nothing else.
#   install.sh --tarball <file>      a release you already downloaded; its .sha256 file must sit beside it
#   install.sh --url <https-url>     the tarball's address; <url>.sha256 is downloaded too
# Options: --sha256 <hex> takes the checksum from you instead of a file; --dir <folder> is where the release
# folder goes (default: the current folder). It stops, and unpacks nothing, unless the checksum matches.
# It never runs anything from the release, and it touches no server or AWS account.
set -euo pipefail

fail() { echo "install.sh: $*" >&2; exit 1; }
usage() { sed -n '2,7p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

tarball="" url="" want="" dest="."
while [ $# -gt 0 ]; do
  case "$1" in
    --tarball) tarball="${2:?--tarball needs a file}"; shift 2 ;;
    --url) url="${2:?--url needs an address}"; shift 2 ;;
    --sha256) want="${2:?--sha256 needs a value}"; shift 2 ;;
    --dir) dest="${2:?--dir needs a folder}"; shift 2 ;;
    *) usage ;;
  esac
done
{ [ -n "$tarball" ] || [ -n "$url" ]; } && ! { [ -n "$tarball" ] && [ -n "$url" ]; } || usage
[ -d "$dest" ] || fail "$dest is not a folder"
dest="$(cd "$dest" && pwd -P)"
for tool in tar gzip python3; do command -v "$tool" >/dev/null || fail "$tool is needed and was not found"; done
if command -v sha256sum >/dev/null; then sha() { sha256sum "$1" | cut -d' ' -f1; }; else sha() { shasum -a 256 "$1" | cut -d' ' -f1; }; fi

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

if [ -n "$url" ]; then
  [[ "$url" == https://* ]] || fail "the address must start with https://"
  command -v curl >/dev/null || fail "curl is needed for --url and was not found"
  tarball="$scratch/$(basename "$url")"
  curl -fsSL -o "$tarball" "$url" || fail "could not download $url"
  [ -n "$want" ] || curl -fsSL -o "$tarball.sha256" "$url.sha256" || fail "could not download $url.sha256"
fi
[ -f "$tarball" ] || fail "$tarball is not a file"
if [ -z "$want" ]; then
  [ -f "$tarball.sha256" ] || fail "no checksum: expected $tarball.sha256, or pass --sha256 <hex>"
  want="$(cut -d' ' -f1 < "$tarball.sha256")"
fi
[[ "$want" =~ ^[0-9a-f]{64}$ ]] || fail "the checksum is not 64 lowercase hex digits"
got="$(sha "$tarball")"
[ "$got" = "$want" ] || fail "checksum mismatch: the file does not match its checksum (expected ${want:0:12}..., got ${got:0:12}...). Nothing was unpacked."

# Read the names first: one folder, no absolute path, no "..", no link.
tar -tzf "$tarball" > "$scratch/names" || fail "$tarball is not a readable tarball"
python3 -I - "$scratch/names" > "$scratch/top" <<'PY' || fail "the tarball does not hold exactly one release folder with safe paths"
import re, sys
tops = set()
for line in open(sys.argv[1], encoding="utf-8"):
    p = line.rstrip("\n")
    parts = [x for x in p.split("/") if x]
    if p.startswith("/") or ".." in parts or not parts:
        sys.exit(1)
    tops.add(parts[0])
if len(tops) != 1 or not re.fullmatch(r"hermes-ops-[0-9][0-9A-Za-z.\-]*", next(iter(tops))):
    sys.exit(1)
print(tops.pop())
PY
top="$(cat "$scratch/top")"
tar -tvzf "$tarball" | cut -c1 > "$scratch/types"  # written to a file: grep -q on a pipe can hide its own match under pipefail
if grep -qvE '^[-d]' "$scratch/types"; then fail "the tarball holds something other than files and folders (a link or a device); not unpacked"; fi
[ ! -e "$dest/$top" ] || fail "$dest/$top already exists; move it or pass --dir"

tar -xzf "$tarball" -C "$dest"
[ "$(cat "$dest/$top/VERSION" 2>/dev/null)" = "${top#hermes-ops-}" ] || fail "VERSION does not match the folder name ($top)"

cat <<NEXT
Unpacked $top (checksum ok) into $dest. Nothing was run and nothing was changed on any server.
Next:
  1. cd "$dest/$top"
  2. ./setup                 asks for your values, checks each credential, writes instances/<name>/<name>.env
  3. open docs/setup/ORDER.md and follow it: the server and the AWS module, then
     generic/bootstrap/bootstrap-all.sh <ssh-host> instances/<name>/<name>.env
You need on this Mac: git, python3 (3.10 or newer), ssh, rsync, the AWS CLI, Terraform and jq.
NEXT
