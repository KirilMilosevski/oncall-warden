#!/usr/bin/env bash
# Install Docker Engine from Docker's apt repository (docs.docker.com/engine/install/ubuntu)
# and add the calling user to the docker group.
# Run as the admin user over SSH: ssh <host> 'bash -s' < generic/bootstrap/install-docker.sh
set -euo pipefail

admin_user="$(id -un)"

echo "== keyring"
sudo apt-get update -q
sudo apt-get install -y -q ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo "== repository"
codename="$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")"
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${codename}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
cat /etc/apt/sources.list.d/docker.sources

echo "== install"
sudo apt-get update -q
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker version --format 'server {{.Server.Version}}'
systemctl is-enabled docker

echo "== add ${admin_user} to docker group"
sudo usermod -aG docker "${admin_user}"

echo "== same session, without sudo (expected to fail until the next login):"
docker run --rm hello-world || echo "== same session: no access"
