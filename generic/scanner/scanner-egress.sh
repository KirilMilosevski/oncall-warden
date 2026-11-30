#!/usr/bin/env bash
# Opens and closes the scanner user's network. Installed to /usr/local/sbin; the refresh unit runs `open` before
# it starts and `close` after it ends, whatever way it ends.
#   hermes-scanner-egress open|close|remove|status
#
# Closed (the normal state, set at boot): every packet the scanner user sends is rejected, except DNS to the
# server's own resolver on loopback. Open: it may also reach the vulnerability database hosts on port 443, at the
# addresses they have right now. The rules match the user's ID, so they hold for any process the scanner runs,
# in or out of a unit. The scan unit has no network at all (PrivateNetwork=yes) on top of this.
# The limit is an address, not a bucket: Google's storage servers share addresses with other buckets.
set -euo pipefail

user=scanner
chain=HERMES-SCANNER
hosts=(osv-vulnerabilities.storage.googleapis.com)
# The security bot also reads CISA's known-exploited list (from cisa.gov, or CISA's own GitHub copy when the site
# refuses a cloud address) and the EPSS scores, so those three hosts open as well.
# shellcheck source=/dev/null
[ ! -r /etc/hermes-scanner/security.env ] || . /etc/hermes-scanner/security.env
[ "${SCAN_FEEDS:-no}" != yes ] || hosts+=(www.cisa.gov raw.githubusercontent.com epss.empiricalsecurity.com)
uid="$(id -u "$user")"

setup_chain() { # iptables or ip6tables
  "$1" -w -N "$chain" 2>/dev/null || "$1" -w -F "$chain"
  "$1" -w -C OUTPUT -m owner --uid-owner "$uid" -j "$chain" 2>/dev/null \
    || "$1" -w -I OUTPUT 1 -m owner --uid-owner "$uid" -j "$chain"
  "$1" -w -A "$chain" -o lo -p udp --dport 53 -j ACCEPT
  "$1" -w -A "$chain" -o lo -p tcp --dport 53 -j ACCEPT
}
reject() { "$1" -w -A "$chain" -j REJECT; }

case "${1:-}" in
  close)
    for ipt in iptables ip6tables; do setup_chain "$ipt"; reject "$ipt"; done
    echo "scanner network closed"
    ;;
  open)
    # Resolved more than once and merged, because a large host answers with a different few addresses each time.
    addrs=()
    for _ in 1 2 3 4 5; do
      for host in "${hosts[@]}"; do
        while read -r addr; do addrs+=("$addr"); done < <(getent ahostsv4 "$host" | awk '{print $1}' | sort -u)
      done
      sleep 1
    done
    [ "${#addrs[@]}" -gt 0 ] || { echo "no address for ${hosts[*]}; the network stays closed" >&2; exit 1; }
    setup_chain iptables
    while read -r addr; do iptables -w -A "$chain" -d "$addr" -p tcp --dport 443 -j ACCEPT; done < <(printf '%s\n' "${addrs[@]}" | sort -u)
    reject iptables
    setup_chain ip6tables; reject ip6tables
    echo "scanner network open to $(printf '%s\n' "${addrs[@]}" | sort -u | wc -l | tr -d ' ') addresses of ${hosts[*]}"
    ;;
  remove)  # uninstall: no rule may outlive the user, whose ID another account could be given later
    for ipt in iptables ip6tables; do
      while "$ipt" -w -D OUTPUT -m owner --uid-owner "$uid" -j "$chain" 2>/dev/null; do :; done
      "$ipt" -w -F "$chain" 2>/dev/null && "$ipt" -w -X "$chain" 2>/dev/null || true
    done
    echo "scanner network rules removed"
    ;;
  status)
    iptables -w -S "$chain"
    ;;
  *) echo "usage: hermes-scanner-egress open|close|remove|status" >&2; exit 2 ;;
esac
