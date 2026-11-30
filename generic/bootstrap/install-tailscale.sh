#!/usr/bin/env bash
# Install Tailscale from its apt repository (pkgs.tailscale.com) and join the tailnet.
# Prints a login link; open it in a browser signed in to the tailnet's account.
# Run as the admin user over SSH, keeping the laptop awake until it prints "joined":
#   ssh <host> 'TS_HOSTNAME=<name> bash -s' < generic/bootstrap/install-tailscale.sh
set -euo pipefail

: "${TS_HOSTNAME:?set TS_HOSTNAME to the machine name to show in the tailnet}"
codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"

echo "== repository (${codename})"
curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.noarmor.gpg" | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.tailscale-keyring.list" | sudo tee /etc/apt/sources.list.d/tailscale.list

echo "== install"
sudo apt-get update -q
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q tailscale
systemctl is-enabled tailscaled
tailscale version | head -n 1

echo "== join tailnet as ${TS_HOSTNAME}: open the login link below"
sudo tailscale up --hostname="${TS_HOSTNAME}"

echo "== joined"
tailscale ip -4
tailscale status
