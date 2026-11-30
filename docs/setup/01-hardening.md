# Phase 1: VPS hardening

Status: done.

## Goal

A hardened server: an `opsadmin` sudo user, no root or password SSH, automatic security updates, Docker, and SSH reachable only over Tailscale.

## Steps

All commands run from the Mac. Each step proves the new way in works before the old one is closed, so a mistake never locks us out.

### 1. Create `opsadmin` (as root)

```bash
ssh -o User=root <host> 'set -e
  ssh-keygen -lf /root/.ssh/authorized_keys
  useradd -m -s /bin/bash -G sudo opsadmin
  install -d -m 700 -o opsadmin -g opsadmin /home/opsadmin/.ssh
  install -m 600 -o opsadmin -g opsadmin /root/.ssh/authorized_keys /home/opsadmin/.ssh/authorized_keys
  tmp="$(mktemp)"
  echo "opsadmin ALL=(ALL) NOPASSWD:ALL" > "$tmp"
  visudo -cf "$tmp"
  install -m 440 -o root -g root "$tmp" /etc/sudoers.d/90-opsadmin
  rm -f "$tmp"'
```

- **Why:** a normal user for daily work. Root access goes through `sudo`.
- `ssh-keygen -lf` lists the keys root trusts, so you copy only your own key. Expect one line with the fingerprint from [phase 0](00-prerequisites.md).
- `install` creates the folder and file with the owner and permissions in one go (`700` folder, `600` file). `sshd` ignores keys with loose permissions.
- The sudo rule is written to a temporary file and checked with `visudo -cf` first; only a file that parses is installed into `/etc/sudoers.d/` (`set -e` stops the script on a failed check). A broken file there can break `sudo` for everyone. `NOPASSWD` is the owner's choice (see [decisions](../decisions.md#ssh-access)).
- **Expect:** the fingerprint line, then `/tmp/tmp.XXXXXXXXXX: parsed OK` (a random temporary name).

Check:

```bash
ssh <host> 'whoami; id; sudo -n true && echo "sudo without password: OK"'
```

**Expect:** `opsadmin`, then `groups=…27(sudo)`, then `sudo without password: OK`. `sudo -n` fails instead of asking for a password, so it proves `NOPASSWD` works.

### 2. Turn off root and password login (as `opsadmin`)

First open a root session in its own terminal and leave it open: `ssh -o User=root <host>`. Reloading `sshd` does not end existing sessions, so this is the lifeline if the new settings lock you out. Close it once the checks below pass.

```bash
ssh <host> 'set -e
  ls /etc/ssh/sshd_config.d/
  printf "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n" | sudo tee /etc/ssh/sshd_config.d/10-hardening.conf
  sudo sshd -t
  sudo sshd -T | grep -Ei "^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication) "
  sudo systemctl reload ssh'
```

- **Why:** root and passwords are what scanners try first. After this, the only way in is `opsadmin` with the key.
- `KbdInteractiveAuthentication` is a second way of typing a password. Turning off only `PasswordAuthentication` can leave it open.
- `sshd` keeps the **first** value it reads, and files in `sshd_config.d/` are read in alphabetical order. `10-` therefore wins over a `50-cloud-init.conf`. On this server the folder was empty, but other images ship one with `PasswordAuthentication yes`.
- `sshd -t` tests the syntax. Because of `set -e`, nothing reloads if it fails. `sshd -T` prints the settings `sshd` will actually use.
- **Expect:** `permitrootlogin no`, `passwordauthentication no`, `kbdinteractiveauthentication no`.

### 3. Automatic security updates and nightly reboot

Check what the image already has:

```bash
ssh <host> 'dpkg-query -W -f="\${Status} \${Version}\n" unattended-upgrades
  cat /etc/apt/apt.conf.d/20auto-upgrades
  systemctl is-enabled apt-daily.timer apt-daily-upgrade.timer
  timedatectl show -p Timezone --value'
```

**Expect** on Hetzner's Ubuntu 24.04: `install ok installed`, both `APT::Periodic` values `"1"`, both timers `enabled`, timezone `Etc/UTC`. Automatic security updates are on by default; only the reboot is missing.

Install pending updates and turn on the nightly reboot:

```bash
ssh <host> 'set -e
  sudo apt-get update -q
  sudo DEBIAN_FRONTEND=noninteractive apt-get -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold full-upgrade
  printf "Unattended-Upgrade::Automatic-Reboot \"true\";\nUnattended-Upgrade::Automatic-Reboot-Time \"04:00\";\n" | sudo tee /etc/apt/apt.conf.d/52-auto-reboot
  apt-config dump | grep -i "Automatic-Reboot"
  sudo unattended-upgrade --dry-run
  cat /var/run/reboot-required.pkgs 2>/dev/null || echo "no reboot needed"'
```

- **Why the reboot:** kernel and `libc` fixes only take effect after a reboot. Without it they wait until someone remembers.
- **Why a separate file:** apt reads `/etc/apt/apt.conf.d/` in alphabetical order and the **last** value wins (the opposite of `sshd`). `52-` comes after Ubuntu's `50unattended-upgrades`, and Ubuntu's file stays untouched, so package updates never ask about it.
- `--force-confold` keeps existing config files when a package ships a new version, so the upgrade never stops at a question.
- **04:00 is server time, which is UTC.** Pick an hour that is night where you are. Keep the server on UTC so log and AWS timestamps line up.
- **Expect:** `apt-config dump` shows both reboot settings. The dry run prints nothing right after a full upgrade (nothing left to install). The last command lists the packages waiting for a reboot (here `linux-image-…`, `libc6`).

Reboot once by hand and wait for SSH to come back:

```bash
ssh <host> 'sudo systemctl reboot'; sleep 3; until ssh -o BatchMode=yes -o ConnectTimeout=4 <host> 'uname -r; uptime -p'; do date +%T; sleep 3; done
```

**Expect** (about 15 seconds in total):

| SSH says | Meaning |
|---|---|
| `Connection … closed by remote host` | the server ended the session to reboot |
| `Operation timed out` | the machine is down, nothing answers |
| `Connection refused` | the machine is up, `sshd` not started yet |
| kernel version and `up 0 minutes` | back, running the new kernel |

### 4. Docker

```bash
ssh <host> 'bash -s' < generic/bootstrap/install-docker.sh
```

[`generic/bootstrap/install-docker.sh`](../../generic/bootstrap/install-docker.sh) follows Docker's own Ubuntu guide: a signing key in `/etc/apt/keyrings/docker.asc`, the repository in `/etc/apt/sources.list.d/docker.sources`, then `docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin` and `docker-compose-plugin`. It adds the user running it to the `docker` group.

- **Why Docker's repository:** Ubuntu's `docker.io` package and the snap lag behind and differ from Docker's docs.
- **Why the `docker` group is fine here:** members can control the root-owned Docker engine, so the group equals root. `opsadmin` already has passwordless `sudo`, so it gains nothing new.
- **Docker and firewalls:** Docker can publish ports past `ufw` on the server. The Hetzner firewall sits outside the server, so a published container port still cannot be reached from the internet.
- **Expect:** `server 29.x`, `enabled`, then in the **same** session `permission denied while trying to connect to the docker API at unix:///var/run/docker.sock`. Group membership is read at login, so it only applies to the next SSH session.

Check in a new session:

```bash
ssh <host> 'id -nG; docker run --rm hello-world | head -n 3'
```

**Expect:** `opsadmin sudo docker`, then `Hello from Docker!`.

### 5. Tailscale, then remove public SSH

**Owner, before starting (free, no payment):**

1. Create a Tailscale account at `login.tailscale.com` with **Sign in with GitHub** as `<github-user>`. Use a private browser window, because a normal window signs in with whichever GitHub account is active there (it may not be the one you want). Check the account name on the authorize page.
2. Install the Tailscale app on the Mac. Its login link opens the default browser; copy that link into the private window instead of approving it there.
3. In the app's settings, turn on **Launch at login**. SSH to the server depends on it.

Install on the server and join the tailnet:

```bash
ssh -o ServerAliveInterval=15 <host> 'TS_HOSTNAME=<host> bash -s' < generic/bootstrap/install-tailscale.sh
```

- [`generic/bootstrap/install-tailscale.sh`](../../generic/bootstrap/install-tailscale.sh) adds `pkgs.tailscale.com`, installs `tailscale`, then runs `sudo tailscale up --hostname=…`, which prints a login link and waits.
- **Owner:** open the link in the private window signed in as `<github-user>`, check the device name, click Connect. Keep the laptop awake: if it sleeps, the SSH session and the waiting command die and the link is useless. Rerun to get a fresh one.
- **Expect:** `Success.`, the server's Tailscale address (`100.x.x.x`), and a `tailscale status` table listing the server and the Mac.
- Tailscale SSH (`tailscale up --ssh`) is **not** used. It would replace the SSH key with the Tailscale login; we keep normal SSH and use Tailscale only as the network path.

Prove SSH over Tailscale **before** closing public SSH:

```bash
/Applications/Tailscale.app/Contents/MacOS/Tailscale status
ssh -o StrictHostKeyChecking=accept-new -o HostName=<TAILSCALE_IP> <host> 'whoami; hostname'
for h in <SERVER_IP> <TAILSCALE_IP>; do ssh-keygen -lF "$h" | grep ED25519; done
```

- **Expect:** both devices in the status list, `opsadmin`, and the **same** ED25519 fingerprint for both addresses. The new address gets its own `known_hosts` entry; matching fingerprints prove it is the same server.
- If the status says `Tailscale is stopped`, switch Tailscale on in the Mac menu bar first.

Point the alias at the Tailscale address. In `~/.ssh/config`, set `HostName <TAILSCALE_IP>` in the `Host <host>` block, then check:

```bash
ssh -G <host> | grep -E '^(hostname|user) '
ssh <host> whoami
```

**Owner, then close the old door:**

1. With Terraform ([18](18-terraform.md)): set `ssh_allowed_cidrs = []` in `hetzner.tfvars`, then plan and apply, or a later apply reopens port 22. In the console instead: Hetzner console, Firewalls, `<host>-ssh`, Inbound: delete the TCP 22 rule. Keep the firewall attached with **no inbound rules** (deny all inbound). Leave outbound open; Tailscale needs it.
2. Tailscale admin console, Machines: on the **server** row, ⋯, **Disable key expiry**. On the **Mac** row, leave key expiry **enabled**. A laptop re-authenticating every 180 days is good hygiene; a server cannot log itself back in, and with public SSH closed an expired server key is a lockout.

Check key expiry from the server's side (the two rows look alike in the console, and the mistake only shows months later):

```bash
ssh <host> 'bash -s' < generic/bootstrap/tailscale-key-expiry.sh
```

**Expect:** `self  <host>  KeyExpiry: none (disabled)` and a date for the Mac.

## Verify

After step 2:

```bash
ssh -o BatchMode=yes -o User=root <host> whoami
ssh -o BatchMode=yes -o PubkeyAuthentication=no -o PreferredAuthentications=password,keyboard-interactive <host> whoami
ssh -o BatchMode=yes <host> whoami
```

| Test | Expect |
|---|---|
| Root with the correct key | `Permission denied (publickey)` |
| `opsadmin` with password only | `Permission denied (publickey)` |
| `opsadmin` with the key | `opsadmin` |

The method list in brackets changed from `(publickey,password)` to `(publickey)`: the server no longer offers password login at all.

After step 5:

```bash
ssh -o BatchMode=yes -o ConnectTimeout=8 -o HostName=<SERVER_IP> <host> whoami
ssh -o BatchMode=yes <host> whoami
```

| Test | Expect |
|---|---|
| SSH to the public IP | `Operation timed out` (the Hetzner firewall drops it) |
| SSH through the alias (Tailscale) | `opsadmin` |

Phase 1 is done when all of these hold:

| Check | Expect |
|---|---|
| Root login | refused |
| Password login | not offered |
| Security updates | on, nightly reboot at 04:00 UTC, current kernel running |
| Docker | `hello-world` runs without `sudo` |
| SSH | works over Tailscale, times out on the public IP |
| Tailscale key expiry | disabled for the server, enabled for the Mac |

## Undo

- **Step 5:** re-add the inbound rule (TCP 22 from `<HOME_IP>/32`) in the Hetzner firewall first, and set `HostName <SERVER_IP>` in `~/.ssh/config`. Then on the server `sudo tailscale logout && sudo apt-get remove -y tailscale`, and delete the machine in the Tailscale admin console. If both Tailscale and SSH are broken, use the Hetzner web console (see step 2's undo).
- **Step 4:** `sudo apt-get purge -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin`, then `sudo rm -rf /var/lib/docker /var/lib/containerd /etc/apt/sources.list.d/docker.sources /etc/apt/keyrings/docker.asc`. This deletes all images and containers.
- **Step 3:** `sudo rm /etc/apt/apt.conf.d/52-auto-reboot` stops the nightly reboot. Security updates keep installing. Installed updates are not rolled back.
- **Step 2:** `sudo rm /etc/ssh/sshd_config.d/10-hardening.conf && sudo systemctl reload ssh`. If SSH is broken, use the Hetzner web console (server, then Console). Root has no password, so first use "Reset root password" in the Hetzner console.
- **Step 1:** `sudo rm /etc/sudoers.d/90-opsadmin`, then as root `userdel -r opsadmin`. Do this only after root login works again.

## Lessons

- **`PermitRootLogin no` blocks root completely, even with a valid key.** The user itself is forbidden, so root access always goes through `opsadmin` and `sudo`, and leaves a log entry.
- **With `NOPASSWD`, the SSH key is the only lock.** Whoever holds it is root. Keep it only on the Mac, and revoke it by deleting its line in `authorized_keys`.
- **Open the new door before closing the old one.** Prove `opsadmin` and `sudo` work before turning off root, and keep a root session open while reloading `sshd`.
- **Check the effective config, not only your file.** `sshd -T` shows what `sshd` will really do; `apt-config dump` does the same for apt.
- **Config precedence differs per program.** `sshd` keeps the first value it reads, apt keeps the last. Name drop-in files so they land on the winning side.
- **Timeout, refused, denied tell you how far you got.** Timeout: nothing answered (machine down or firewall). Refused: machine up, no `sshd` listening. Denied: `sshd` answered and rejected the login.
- **Group membership is read at login.** A running session keeps its old groups; the next SSH session gets the new ones.
- **The server has no open inbound ports.** Both ends make outbound connections to Tailscale and build an encrypted path between them, so nothing has to listen on the internet. Getting in takes the Tailscale account, the SSH key and the `opsadmin` user.
- **OAuth signs in whoever the browser already is.** With two GitHub accounts on one Mac, use a private window (or one browser profile per area) for every sign-in.
- **Verify settings from the machine's side.** The key-expiry toggle was first set on the wrong row; the check script caught it.
