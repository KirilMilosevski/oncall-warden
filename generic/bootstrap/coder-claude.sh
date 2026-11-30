#!/usr/bin/env bash
# Installs Claude Code for the coder jobs, owned by root, so a job cannot replace the binary that later
# jobs run. Run as root on the server. The binary comes from Anthropic's download site and must match the
# SHA-256 in that version's manifest, as the official install.sh checks. Auto-updates are off in the job
# unit, so run this again to update.
#   coder-claude.sh [version]   (default: the latest release)
set -euo pipefail
base=https://downloads.claude.ai/claude-code-releases
dest=/usr/local/lib/hermes-coder/bin
version="${1:-$(curl -fsSL "$base/latest")}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a version: $version" >&2; exit 1; }
case "$(uname -m)" in
  x86_64|amd64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
platform="linux-$arch"
if ldd /bin/ls 2>&1 | grep -q musl; then platform="linux-$arch-musl"; fi
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/manifest.json" "$base/$version/manifest.json"
sum="$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["platforms"][sys.argv[2]]["checksum"])' \
  "$tmp/manifest.json" "$platform")"
[[ "$sum" =~ ^[a-f0-9]{64}$ ]] || { echo "no checksum for $platform in the manifest" >&2; exit 1; }
curl -fsSL -o "$tmp/claude" "$base/$version/$platform/claude"
echo "$sum  $tmp/claude" | sha256sum -c --quiet - || { echo "checksum mismatch, nothing installed" >&2; exit 1; }
install -d -m 755 -o root -g root "$dest"
install -m 755 -o root -g root "$tmp/claude" "$dest/claude"
echo "claude $version installed at $dest/claude ($platform, sha256 ${sum:0:12}…)"
