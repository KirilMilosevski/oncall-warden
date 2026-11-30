#!/usr/bin/env bash
# Keep bot sandboxes away from the server, private networks and the tailnet; the public
# internet stays reachable. Installed to /usr/local/sbin and run by
# generic/services/hermes-sandbox-firewall.service.
#   hermes-sandbox-firewall up|down
#
# The rules sit in mangle PREROUTING because that runs before routing and before the filter
# table, so the order of Docker's and Tailscale's filter chains cannot get ahead of them.
# ts-forward accepts everything leaving through tailscale0, and traffic to the server's own
# addresses never passes FORWARD, so DOCKER-USER alone would not cover both cases.
#
# Rootless Podman has no bridge on the host: a process owned by the bot's Linux user carries the
# sandbox's traffic, so those packets leave through OUTPUT and the bridge rules never see them.
# Each user in HERMES_BOT_USERS (space-separated, in /etc/hermes-sandbox-firewall.env) gets the
# same limits in OUTPUT, for IPv4 and IPv6, which also covers that user's processes on the host.
# The rule matches the user's ID and its /etc/subuid range, because a process it maps to another
# ID in a user namespace would otherwise leave unmatched. It cannot see a request a root service
# makes for the user, which is why generic/services/tailscaled-socket.conf also exists.
set -euo pipefail

chain=HERMES-SANDBOX
bridges=(docker0 br-+)
blocked=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,169.254.0.0/16
user_chain=HERMES-BOT-USERS
blocked6=fc00::/7,fe80::/10,ff00::/8
env_file=/etc/hermes-sandbox-firewall.env
HERMES_BOT_USERS=""
# shellcheck disable=SC1090 # root-owned, written by the admin
[ ! -r "$env_file" ] || . "$env_file"
read -r -a bot_users <<<"$HERMES_BOT_USERS"

ipt() { iptables -w -t mangle "$@"; }

remove_user_jumps() { # iptables or ip6tables
  local rule
  while read -r rule; do
    [ -n "$rule" ] || continue
    # shellcheck disable=SC2086 # the saved rule must split back into arguments
    "$1" -w -D ${rule#-A }
  done < <("$1" -w -S OUTPUT | grep -F -- "-j $user_chain" || true)
}

case "${1:-}" in
  up)
    # Check every user first, so a bad name cannot leave the others half-protected.
    owners=()
    for user in "${bot_users[@]}"; do
      id -u "$user" >/dev/null || { echo "unknown bot user: $user" >&2; exit 1; }
      range="$(awk -F: -v u="$user" '$1 == u { print $2 "-" $2 + $3 - 1 }' /etc/subuid)"
      [ -n "$range" ] || { echo "no /etc/subuid range for: $user" >&2; exit 1; }
      owners+=("$user" "$range")
    done
    echo "bot users: ${#bot_users[@]}"
    ipt -N "$chain" 2>/dev/null || ipt -F "$chain"
    # Replies to connections the host opened still get through. REPLY keeps a connection the
    # sandbox opened while these rules were off from surviving once they are back.
    ipt -A "$chain" -m conntrack --ctstate RELATED,ESTABLISHED --ctdir REPLY -j RETURN
    ipt -A "$chain" -m addrtype --dst-type LOCAL -j DROP
    ipt -A "$chain" -m addrtype --dst-type BROADCAST -j DROP
    ipt -A "$chain" -d "$blocked" -j DROP
    for bridge in "${bridges[@]}"; do
      ipt -C PREROUTING -i "$bridge" -j "$chain" 2>/dev/null \
        || ipt -I PREROUTING 1 -i "$bridge" -j "$chain"
    done
    for fw in iptables ip6tables; do
      "$fw" -w -N "$user_chain" 2>/dev/null || "$fw" -w -F "$user_chain"
      "$fw" -w -A "$user_chain" -m conntrack --ctstate RELATED,ESTABLISHED --ctdir REPLY -j RETURN
    done
    # The local DNS resolver is the one local service a bot user's processes need.
    for proto in udp tcp; do
      iptables -w -A "$user_chain" -d 127.0.0.53/32 -p "$proto" --dport 53 -j RETURN
    done
    # The bot's own gateway and the Claude plugin's per-request relay listen on random loopback
    # ports, and the bot's processes on the host must reach them. iptables cannot match who owns the
    # listener, so this opens every loopback listener in that range to the user. Only the user's own
    # ID gets this, never its mapped range. The sandbox has its own network namespace and slirp4netns does not
    # forward to the host's loopback, so this rule never sees the sandbox's traffic.
    read -r port_lo port_hi </proc/sys/net/ipv4/ip_local_port_range
    for user in "${bot_users[@]}"; do
      iptables -w -A "$user_chain" -o lo -s 127.0.0.1 -d 127.0.0.1 -p tcp --dport "$port_lo:$port_hi" \
        -m owner --uid-owner "$(id -u "$user")" -j RETURN
    done
    iptables -w -A "$user_chain" -m addrtype --dst-type LOCAL -j DROP
    iptables -w -A "$user_chain" -m addrtype --dst-type BROADCAST -j DROP
    iptables -w -A "$user_chain" -m addrtype --dst-type MULTICAST -j DROP
    iptables -w -A "$user_chain" -d "$blocked" -j DROP
    ip6tables -w -A "$user_chain" -m addrtype --dst-type LOCAL -j DROP
    ip6tables -w -A "$user_chain" -d "$blocked6" -j DROP
    for fw in iptables ip6tables; do
      remove_user_jumps "$fw"
      for owner in "${owners[@]}"; do
        "$fw" -w -I OUTPUT 1 -m owner --uid-owner "$owner" -j "$user_chain"
      done
    done
    ;;
  down)
    for bridge in "${bridges[@]}"; do
      while ipt -C PREROUTING -i "$bridge" -j "$chain" 2>/dev/null; do
        ipt -D PREROUTING -i "$bridge" -j "$chain"
      done
    done
    ipt -F "$chain" 2>/dev/null || true
    ipt -X "$chain" 2>/dev/null || true
    for fw in iptables ip6tables; do
      remove_user_jumps "$fw"
      "$fw" -w -F "$user_chain" 2>/dev/null || true
      "$fw" -w -X "$user_chain" 2>/dev/null || true
    done
    ;;
  *)
    echo "usage: $0 up|down" >&2
    exit 2
    ;;
esac
