#!/usr/bin/env bash
# Print each tailnet node's key expiry as this machine sees it.
# A server should show "none (disabled)"; laptops keep an expiry date.
# Run over SSH: ssh <host> 'bash -s' < generic/bootstrap/tailscale-key-expiry.sh
set -euo pipefail

status_file="$(mktemp)"
trap 'rm -f "$status_file"' EXIT
tailscale status --json > "$status_file"

python3 - "$status_file" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
nodes = [("self", s["Self"])] + [("peer", p) for p in (s.get("Peer") or {}).values()]
for kind, n in nodes:
    print(f'{kind:4}  {n.get("HostName") or "":20}  KeyExpiry: {n.get("KeyExpiry", "none (disabled)")}')
PY
