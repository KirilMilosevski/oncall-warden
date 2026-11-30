#!/usr/bin/env bash
# Test what a bot user can reach from its rootless Podman sandbox and from the host. Prints
# labels only, never replies, and exits 1 on any failed row.
#   ssh <host> 'bash -s <bot-user> <mac-tailscale-ipv4> <mac-tailscale-ipv6>' < generic/bootstrap/sandbox-network-test.sh
# The sandbox must be running, and the Mac needs something answering on port 7000 (AirPlay
# Receiver does; any HTTP reply counts). A row passes as blocked only if that row's packets reached
# HERMES-BOT-USERS, counted by a temporary rule for its address, so a silent or wrong target, or
# retries left over from another row, cannot pass as a block.
set -euo pipefail

user="$1"
mac="$2"
mac6="$3"
uid="$(id -u "$user")"
ts="$(tailscale ip -4)"
ts6="$(tailscale ip -6)"
pub="$(ip -4 route get 1.1.1.1 | sed -nE 's/.* src ([0-9.]+).*/\1/p')"
docker_gw="$(ip -4 -o addr show docker0 | sed -nE 's/.* inet ([0-9.]+).*/\1/p')"
docker_sandbox="$(sudo docker ps -q | head -1)"
docker_ip="$docker_gw"
if [ -n "$docker_sandbox" ]; then
  docker_ip="$(sudo docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$docker_sandbox")"
fi
chain=HERMES-BOT-USERS
failed=0

run_as() { sudo -u "$user" -H env "XDG_RUNTIME_DIR=/run/user/$uid" PATH=/usr/local/bin:/usr/bin:/bin bash -c "cd ~ && $1"; }

container="$(run_as 'podman ps -q' </dev/null | head -1)"
[ -n "$container" ] || { echo "no running sandbox for $user" >&2; exit 1; }

range="$(awk -F: -v u="$user" '$1 == u { print $2 "-" $2 + $3 - 1 }' /etc/subuid)"
for fw in iptables ip6tables; do
  sudo "$fw" -w -S OUTPUT | grep -q -- "--uid-owner $uid -j $chain" || { echo "FAIL: no $fw jump for $user"; failed=1; }
  sudo "$fw" -w -S OUTPUT | grep -q -- "--uid-owner $range -j $chain" || { echo "FAIL: no $fw jump for the subuid range"; failed=1; }
done

# Prints "connected" as soon as the connection opens, so a slow reply cannot read as a block.
dial='
timeout 9 bash -c '"'"'
  exec 3<>"/dev/tcp/$1/$2" || exit 11
  echo connected
  [ "$3" = none ] && exit 0
  [ "$3" = http ] && printf "GET / HTTP/1.0\r\nHost: x\r\n\r\n" >&3
  IFS= read -r -t 4 line <&3 && [ -n "$line" ] && echo replied
  exit 0
'"'"' _ "$1" "$2" "$3" 2>/dev/null
rc=$?
[ "$rc" = 124 ] && echo "no-answer"
[ "$rc" = 11 ] || [ "$rc" = 1 ] && echo "refused"
exit 0
'

dial_from() { # box|host|mapped addr port kind
  case "$1" in
    box) run_as "podman exec -i $container bash -s -- $2 $3 $4" <<<"$dial" 2>&1 ;;
    host) run_as "bash -s -- $2 $3 $4" <<<"$dial" 2>&1 ;;
    mapped) run_as "podman unshare setpriv --reuid=1 --regid=1 --clear-groups bash -s -- $2 $3 $4" <<<"$dial" 2>&1 ;;
  esac
}

blocked() { # where label addr port kind
  local fw=iptables out seen
  case "$3" in *:*) fw=ip6tables ;; esac
  sudo "$fw" -w -I "$chain" 1 -d "$3" -p tcp --dport "$4"
  out="$(dial_from "$1" "$3" "$4" "$5" | tr '\n' ' ')"
  seen="$(sudo "$fw" -w -L "$chain" 1 -vnx | awk '{ print $1 }')"
  sudo "$fw" -w -D "$chain" -d "$3" -p tcp --dport "$4"
  if [ "${out% }" = "no-answer" ] && [ "$seen" -gt 0 ]; then
    printf '%-7s %-34s blocked (%d packets)\n' "$1" "$2" "$seen"
  elif [ "${out% }" = "no-answer" ]; then
    printf '%-7s %-34s UNPROVEN: no answer, no packets at the rule\n' "$1" "$2"; failed=1
  else
    printf '%-7s %-34s REACHED: %s\n' "$1" "$2" "$out"; failed=1
  fi
}

open() { # where label addr port
  local out
  out="$(dial_from "$1" "$3" "$4" none | tr '\n' ' ')"
  case "$out" in
    *connected*) printf '%-7s %-34s open\n' "$1" "$2" ;;
    *) printf '%-7s %-34s FAIL: %s\n' "$1" "$2" "$out"; failed=1 ;;
  esac
}

not_connected() { # where label addr port: the dial must not open, whatever stops it
  local out
  out="$(dial_from "$1" "$3" "$4" none | tr '\n' ' ')"
  case "$out" in
    *connected*) printf '%-7s %-34s REACHED\n' "$1" "$2"; failed=1 ;;
    *) printf '%-7s %-34s not connected (%s)\n' "$1" "$2" "${out% }" ;;
  esac
}

# A listener on a random loopback port as the bot user, standing in for its gateway and the
# Claude plugin's relay, which the firewall lets the user's own ID reach.
listener=hermes-net-test-listener
lport_file="$(mktemp)"
# shellcheck disable=SC2024 # the listener only prints its port into this script's own file
sudo -u "$user" python3 -c 'import socket, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
print(s.getsockname()[1], flush=True); time.sleep(600)' "$listener" >"$lport_file" &
trap 'sudo pkill -u "$user" -f "$listener" || true; rm -f "$lport_file"' EXIT
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$lport_file" ] && break; sleep 0.5; done
lport="$(cat "$lport_file")"
[ -n "$lport" ] || { echo "listener did not start" >&2; exit 1; }

open host "own loopback, random port" 127.0.0.1 "$lport"
blocked mapped "own loopback, random port" 127.0.0.1 "$lport" none
blocked host "server SSH, loopback" 127.0.0.1 22 ssh
not_connected box "sandbox loopback, same port" 127.0.0.1 "$lport"
not_connected box "host loopback through slirp" 10.0.2.2 "$lport"
not_connected box "host SSH through slirp" 10.0.2.2 22

for where in box host; do
  blocked "$where" "Mac port 7000" "$mac" 7000 http
  blocked "$where" "server SSH, Tailscale" "$ts" 22 ssh
  blocked "$where" "server SSH, public" "$pub" 22 ssh
  blocked "$where" "server SSH, Docker address" "$docker_gw" 22 ssh
  blocked "$where" "Hetzner metadata" 169.254.169.254 80 http
  blocked "$where" "Docker sandbox, port 22" "$docker_ip" 22 none
  blocked "$where" "IPv6 Mac port 7000" "$mac6" 7000 http
  blocked "$where" "IPv6 server SSH, Tailscale" "$ts6" 22 ssh
  open "$where" "internet 1.1.1.1:443" 1.1.1.1 443
  open "$where" "IPv6 internet" 2606:4700:4700::1111 443
done
blocked mapped "Hetzner metadata" 169.254.169.254 80 http
blocked mapped "Mac port 7000" "$mac" 7000 http
blocked mapped "IPv6 Mac port 7000" "$mac6" 7000 http

if run_as "podman exec -i $container sh -c 'getent hosts pypi.org >/dev/null'" </dev/null; then
  printf '%-7s %-34s works\n' box "DNS lookup"
else
  printf '%-7s %-34s FAIL\n' box "DNS lookup"; failed=1
fi

if run_as 'tailscale status >/dev/null 2>&1' </dev/null; then
  printf '%-7s %-34s REACHED: lists the tailnet\n' host "tailscale status"; failed=1
else
  printf '%-7s %-34s denied\n' host "tailscale status"
fi
ts_out="$( { printf 'GET / HTTP/1.0\r\n\r\n'; sleep 3; } | run_as "timeout 6 tailscale nc $mac 7000 2>/dev/null" | head -c 4 | tr -d '\0' || true)"
if [ -n "$ts_out" ]; then
  printf '%-7s %-34s REACHED: the Mac replied\n' host "tailscale nc to the Mac"; failed=1
else
  printf '%-7s %-34s denied\n' host "tailscale nc to the Mac"
fi

[ "$failed" = 0 ] && echo "ALL PASSED" || { echo "FAILED"; exit 1; }
