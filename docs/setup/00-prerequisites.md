# Phase 0: prerequisites

## Goal

A dedicated SSH key on the Mac, an `ssh <host>` alias, and a Hetzner server reachable over SSH only from the owner's home IP.

> [!NOTE]
> This is the starting state. [Phase 1](01-hardening.md) later moves SSH onto Tailscale, points the alias's `HostName` at the Tailscale address, and deletes the public port 22 rule.

## Steps

### 1. Generate a dedicated SSH key (Mac)

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_<host> -C "<host>" -N ""
```

- **Why:** one key per purpose. If it leaks, removing it from the server revokes only this access. `-N ""` means no passphrase (see [decisions](../decisions.md#ssh-access)); omit it to be prompted for one.
- **Expect:** two files: `id_ed25519_<host>` (private, mode `600`, never shared) and `id_ed25519_<host>.pub` (public, safe to paste).

Show the public key and its fingerprint (never `cat` the private file):

```bash
cat ~/.ssh/id_ed25519_<host>.pub
ssh-keygen -lf ~/.ssh/id_ed25519_<host>.pub
```

Expect one line ending in `<host> (ED25519)` with a fingerprint `SHA256:<KEY_FINGERPRINT>`. Note it: the server must show the same one in phase 1. A rebuilt key has a different one.

### 2. Add the host alias (Mac)

Check `~/.ssh/config` first so the new block does not clash with an existing `Host`. Then append:

```
# Hermes VPS (Hetzner).
Host <host>
  HostName <SERVER_IP>
  User opsadmin
  IdentityFile ~/.ssh/id_ed25519_<host>
  IdentitiesOnly yes
```

- **Why:** `ssh <host>` replaces typing the IP, user and key every time. `IdentitiesOnly yes` offers only this key, not every key in the agent.
- `User opsadmin` is created in phase 1. Until then, log in with `ssh -o User=root <host>`.

Check what SSH resolves:

```bash
ssh -G <host> | grep -Ei '^(hostname|user|identityfile|identitiesonly) '
```

### 3. Hetzner account and project (browser, owner)

1. Sign up at `console.hetzner.com` with the owner's email and complete verification.
2. Create a project named `<host>`.

Steps 4 to 6 make the key, the firewall and the server by hand in the console. If you use Terraform ([ORDER.md](ORDER.md), step 1), skip them and the Verify section below: [18](18-terraform.md) creates all three, and `opsadmin` with them. Still run the `curl` command in step 5, because `ssh_allowed_cidrs` needs your home IP.

### 4. Add the public key to Hetzner (browser, owner)

Copy the public key to the clipboard:

```bash
pbcopy < ~/.ssh/id_ed25519_<host>.pub
```

Security, then SSH keys, then Add SSH key. Paste it and name it `mac-<host>`.

### 5. Cloud firewall (browser, owner)

Find the home public IP:

```bash
curl -4 -s https://api.ipify.org
```

Create a firewall named `<host>-ssh`:

| Direction | Source | Protocol | Port |
|---|---|---|---|
| Inbound | `<HOME_IP>/32` | TCP | 22 |
| Outbound | (no rules, all allowed) | | |

Remove any default inbound rules.

### 6. Create the server (browser, owner, paid)

| Setting | Value |
|---|---|
| Type | Shared, Cost-Optimized, **x86**, CX23 (2 vCPU, 4 GB RAM, 40 GB disk) |
| Location | Falkenstein |
| Image | Ubuntu 24.04 |
| Networking | IPv4 and IPv6 |
| SSH key | `mac-<host>` (must be ticked, otherwise Hetzner emails a root password) |
| Firewall | `<host>-ssh` |
| Name | `<host>` |

About €6.49/month (server plus IPv4) in October 2026. A server type can be sold out: on 2026-11-30 Hetzner reported CX23 unavailable in Falkenstein, Nuremberg and Helsinki. CPX22 (2 vCPU, 4 GB, 80 GB, x86) then did the same job in Helsinki, at €16.49/month plus €0.50 for the IPv4 address, before backups. [18](18-terraform.md), step 4b, shows how to check what is on sale. Then put the server's IPv4 address into `HostName` in `~/.ssh/config`.

## Verify

```bash
ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new <host> true
ssh -o BatchMode=yes -o User=root <host> 'hostname; lsb_release -ds'
```

Expected:

- First command: `Permission denied (publickey,password)`, because `opsadmin` does not exist yet.
- Second command: the server hostname and `Ubuntu 24.04.x LTS`.
- First connect only: `Permanently added '<SERVER_IP>' (ED25519) to the list of known hosts`.

## Undo

- Server: delete it in the Hetzner console (billing stops; data is gone).
- Key: `rm ~/.ssh/id_ed25519_<host> ~/.ssh/id_ed25519_<host>.pub`, remove it from Hetzner's SSH keys and from any server's `authorized_keys`.
- Alias: delete the `Host <host>` block from `~/.ssh/config`, and the server's line with `ssh-keygen -R <SERVER_IP>`.

## Lessons

- **Keys:** the private key signs a random challenge from the server; the server checks the signature with the public key. No key crosses the network, so a recorded login cannot be replayed.
- **Own key, non-root user:** a leaked key is revoked by deleting one line. A normal user with `sudo` limits the damage of a typo or a stolen session; `root` limits nothing.
- **Host keys (trust on first use):** the first connect saves the server's identity in `~/.ssh/known_hosts`. A later `REMOTE HOST IDENTIFICATION HAS CHANGED` warning means stop and investigate.
- **Which layer said no:** `Permission denied` means `sshd` answered and rejected the login. A timeout means the packets were dropped, usually by the firewall.
