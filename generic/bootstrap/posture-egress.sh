#!/usr/bin/env bash
# The posture user's network. Closed except inside the posture scan unit, which opens it for its run: HTTPS to anywhere
# (the AWS endpoints are too many and too changeable to list; the user holds no secret but a read-only role's key, and
# DNS goes through the local resolver only). Installed as /usr/local/sbin/hermes-posture-egress.
#   hermes-posture-egress open|close|remove|status
set -euo pipefail

user=posture
chain=HERMES-POSTURE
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
    echo "posture network closed"
    ;;
  open)
    setup_chain iptables
    iptables -w -A "$chain" -p tcp --dport 443 -j ACCEPT
    reject iptables
    setup_chain ip6tables; reject ip6tables
    echo "posture network open to HTTPS"
    ;;
  remove)  # uninstall: no rule may outlive the user, whose ID another account could be given later
    for ipt in iptables ip6tables; do
      while "$ipt" -w -D OUTPUT -m owner --uid-owner "$uid" -j "$chain" 2>/dev/null; do :; done
      "$ipt" -w -F "$chain" 2>/dev/null && "$ipt" -w -X "$chain" 2>/dev/null || true
    done
    echo "posture network rules removed"
    ;;
  status)
    iptables -w -S "$chain"
    ;;
  *) echo "usage: hermes-posture-egress open|close|remove|status" >&2; exit 2 ;;
esac
