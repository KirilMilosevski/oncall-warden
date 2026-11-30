# Phase 4, first part: the bots user

Status: done. `chief`, the phase 3 bot, runs as `bots` (moved and tested 2026-11-08). Memory caps set and the old `hermes` install removed on 2026-11-10 (steps 11 and 12). The rest of phase 4, the read-only AWS user and host-side tools for `infra`, is in [06](06-aws-tools.md). On a rebuild, [`install-hermes.sh`](../../generic/bootstrap/install-hermes.sh) does steps 1 to 3, and [ORDER.md](ORDER.md) gives the order.

## Goal

Every bot is a Hermes profile under one Linux user, `bots`. That user runs Hermes' sandbox with no access to the `docker` group, cannot read `opsadmin`'s, `claude-runner`'s or `notes-gate`'s files, and cannot reach the server, private networks or other Tailscale devices. The kernel enforces this, because membership of the `docker` group is root-equivalent and rootless Podman has no root service to ask. Why one user for all bots, and what that accepts, is in [decisions](../decisions.md#telegram-gateway-and-desktop-backend).

Tested with Podman 4.9.3, Hermes v0.23.0, Claude Code 2.1.319 and plugin 0.3.4. The docs do not say whether rootless Podman works, so these results come from testing. Check the [configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration), [profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) and [Bot Mode](https://hermes-agent.nousresearch.com/docs/user-guide/bot-mode) pages before a rebuild.

```mermaid
flowchart LR
  subgraph U["Linux user bots, no docker group"]
    G["Gateway"] --> C["Rootless sandbox"]
    G -- "random loopback ports" --> G
    C --> S["slirp4netns process"]
  end
  S --> F["OUTPUT rule for this user<br/>and its mapped IDs"]
  G --> F
  F -- "public internet, DNS" --> I["Internet"]
  F -. "dropped" .-x P["Server, private networks, tailnet"]
```

## Steps

Set `u=bots` on the server. Run commands as that user with:

```bash
sudo -u "$u" -H env XDG_RUNTIME_DIR=/run/user/$(id -u "$u") HERMES_DOCKER_BINARY=/usr/bin/podman PATH=/home/$u/.local/bin:/usr/local/bin:/usr/bin:/bin bash -c 'cd ~ && <command>'
```

`hermes chat` as this user starts a gateway when none is running, and that gateway polls Telegram with any token in `.env`. Keep a bot's token out of this home until its old gateway is stopped (step 10).

### 1. Install Podman

```bash
sudo apt-get install -y --no-install-recommends podman uidmap slirp4netns crun catatonit
```

- **Why these:** `uidmap` maps container users to the bot's user, `slirp4netns` carries the network, and `catatonit` provides `--init`, which Hermes always passes.
- **Expect:** Docker and running bots are unaffected. Hermes looks for Docker before Podman unless told otherwise.

### 2. Create the user

```bash
sudo useradd -m -s /usr/sbin/nologin "$u"
sudo loginctl enable-linger "$u"
```

- **Why linger:** it creates the user's runtime folder and `systemd` manager at boot, with nobody logged in.
- **Expect:** one line for the user in `/etc/subuid`, home mode `750`, `/run/user/<uid>` exists, and `id bots` shows no `docker` group.

### 3. Install Claude Code, Hermes and the plugin

Download `https://claude.ai/install.sh` and `https://hermes-agent.nousresearch.com/install.sh` into the user's home and read both, as in [phase 2](02-hermes-install.md). Then, as the user:

```bash
bash ~/claude-install.sh
bash ~/hermes-install.sh --skip-browser --skip-computer-use --skip-setup </dev/null
hermes plugins install claude-subscription-directsdk </dev/null
install -d -m 700 ~/.claude-bots
podman pull -q docker.io/nousresearch/hermes-sandbox:desktop
```

For a new install, set the keys from [phase 2](02-hermes-install.md), steps 5 and 6, with `claude_config_dir` set to `/home/bots/.claude-bots`, and add:

```bash
hermes config set terminal.docker_image docker.io/nousresearch/hermes-sandbox:desktop
```

- **Why its own install:** `/home/hermes` is closed to other users.
- **Why the full image name:** Podman refuses a short name rather than guess a registry.
- **Expect:** `backend` stays `docker`, which is the setting for both runtimes. About 5.9 GB under `/home/bots`, half of it the sandbox image.

### 4. The owner logs in (interactive, not logged)

```bash
ssh -t <host> 'cd / && sudo -u bots -H env PATH=/home/bots/.local/bin:/usr/bin:/bin CLAUDE_CONFIG_DIR=/home/bots/.claude-bots claude auth login'
```

- Run it in a separate terminal, never through `tools/live.sh`, so the one-time code stays out of the log. The flow is the one in [phase 2](02-hermes-install.md), step 7.
- **Expect:** `Login successful.`, then `claude auth status` with the same `CLAUDE_CONFIG_DIR` shows `"loggedIn": true` and your plan's `"subscriptionType"`, and `.credentials.json` is mode `600`, owner `bots`.

### 5. Limit the user's network

Install the firewall script and unit from [phase 3, step 7](03-telegram-gateway.md#7-keep-sandboxes-off-the-server-and-the-tailnet), then:

```bash
echo 'HERMES_BOT_USERS="bots"' | sudo tee /etc/hermes-sandbox-firewall.env
sudo systemctl restart hermes-sandbox-firewall
```

- **Why a rule per user:** this sandbox has no bridge on the host. A process owned by the bot's user carries its traffic, so it leaves through `OUTPUT` and the bridge rules never see it.
- **Why the ID range:** a rootless user owns a range of IDs in `/etc/subuid`. A process mapped to one of them leaves with that ID, so a rule on the user's own ID alone is bypassed by a host-network container running as UID 1000.
- **Why the loopback exception:** `hermes chat` reaches the gateway, and Claude Code reaches the plugin's per-request relay, on random loopback ports. The script lets the user's own ID, and only that ID, reach `127.0.0.1` over `lo` on the kernel's ephemeral port range (`/proc/sys/net/ipv4/ip_local_port_range`). Without it, chats fail with `Gateway connection failed; no local fallback` and model turns time out.
- **Coverage:** packets from that user's processes on the host and in the sandbox, over IPv4 and IPv6. It cannot see a request a root service makes for the user, which is why step 6 exists.
- **The whole list:** the file replaces the list, so name every bot user. An unknown user or missing `/etc/subuid` range stops the script before it changes anything. Restarting the service briefly flushes the bridge rules too.
- **Expect:** `sudo iptables -S OUTPUT` and `sudo ip6tables -S OUTPUT` each list two jumps to `HERMES-BOT-USERS` per user, its ID and its range, and `sudo iptables -S HERMES-BOT-USERS` lists the `-o lo … --uid-owner <uid> -j RETURN` rule before the `LOCAL` drop.

### 6. Close Tailscale's socket to bot users

```bash
sudo groupadd --system tailscale-local
sudo usermod -aG tailscale-local opsadmin
sudo usermod -aG tailscale-local hermes
sudo mkdir -p /etc/systemd/system/tailscaled.service.d
sudo tee /etc/systemd/system/tailscaled.service.d/hermes-socket.conf < generic/services/tailscaled-socket.conf
sudo systemctl daemon-reload
sudo chgrp tailscale-local /run/tailscale
sudo chmod 0750 /run/tailscale
```

Run the `tee` line with the file from the Mac, as in step 7 of [phase 3](03-telegram-gateway.md).

- **Why:** the socket is open to every user, and `tailscale nc` asks the root-owned daemon to connect. No firewall rule sees whose request that was: a test bot user reached the Mac this way with every other rule in place.
- **Why an allow-list:** a bot user's mapped IDs are not named users, so denying named users would miss them. `bots` is not in the group.
- **Why no restart:** `tailscaled` is the way into the server. The `chgrp` and `chmod` apply it now, and the drop-in applies it at each start.
- **Expect:** `stat -c '%a %G' /run/tailscale` shows `750 tailscale-local`.

### 7. Let the sandbox write its inbox

```bash
sudo setfacl -m u:bots:rwx /srv/hermes-notes/inbox/<bot>
```

[`notes-setup.sh`](../../generic/bootstrap/notes-setup.sh) does this for each inbox when `NOTES_BOT_USER=bots` is set ([phase 8](05-vault.md)).

- **Why:** root in the rootless sandbox is `bots` on the host, which the inbox's `755 notes-gate` mode shuts out. The gate stays the folder's owner, so it can still clear files.
- **Expect:** `getfacl -p /srv/hermes-notes/inbox/<bot>` shows `user:bots:rwx` and owner `notes-gate`. A file the sandbox writes shows as owned by `bots`, mode `644`, which the gate can read.

### 8. Gateway service

```bash
ssh <host> 'HERMES_USER=bots bash -s' < generic/bootstrap/gateway-refresh.sh
set -a; source instances/<name>/<name>.env; set +a
envsubst '${HERMES_USER} ${HERMES_UID} ${HERMES_SUBUID_RANGE}' < generic/services/hermes-bot-user.conf.template | ssh <host> 'f=$(mktemp) && cat > "$f" && sudo install -D -m 644 "$f" /etc/systemd/system/<gateway-unit>.service.d/bot-user.conf && rm "$f" && sudo systemctl daemon-reload'
```

The unit stays stopped until step 10. The `gateway` step of `bootstrap-all.sh` first makes the tool servers' log folders (`gateway-logdirs.sh`), then runs the same script and adds the hardening and memory drop-ins.

- **Why a template:** `bots` owns its home and can rewrite its own Hermes, so running `hermes gateway install` with `sudo` would run code `bots` controls as root. The script writes the unit itself; root runs no Hermes code ([phase 3](03-telegram-gateway.md), step 6). The unit from the template has run on a real server since 2026-11-29.
- **Unit name:** `hermes-gateway-<hash>`, as in [phase 3](03-telegram-gateway.md), step 6. Find it with `systemctl list-unit-files "hermes-gateway*"` and `grep -l User=bots`. Use the name without `.service` for `<gateway-unit>`; a drop-in folder without the suffix is ignored, and the firewall check with it.
- **Expect:** `systemctl cat <gateway-unit>` ends with `bot-user.conf`.
- **Why the drop-in:** it sets `XDG_RUNTIME_DIR` and `HERMES_DOCKER_BINARY=/usr/bin/podman`, and its root `ExecStartPre` lines refuse to start the unit unless the user's OUTPUT jumps exist for both its ID and its range. Rootless Podman has no Docker service that refuses to start without the firewall. Its last two `ExecStartPre` lines replace Podman's helper process at each start, as the bot user and outside the unit's filesystem sandbox, because a helper created inside the sandbox starts no container. This also stops the bot user's running containers; the next command starts one again ([troubleshooting](../troubleshooting.md)).
- **Why a full Podman path:** the docs also show a bare `podman`, but the code silently ignores that and falls back to Docker.

### 9. Backend for the desktop app (removed 2026-11-20)

This step installed `hermes serve` for the desktop app. It was removed in stage 3.2 ([decisions](../decisions.md#desktop-backend-removed-2026-11-20)); the number stays so links to later steps keep working.

### 10. Move an existing bot

1. Copy `config.yaml` (repoint `claude_config_dir` to `/home/bots/.claude-bots`), `.env` with the bot token line commented out, and `SOUL.md`. Test with `hermes chat --oneshot` (see Verify).
2. Stop and disable the old gateway, and stop its sandbox container.
3. Copy `state.db*`, `memories`, `sessions`, `pairing`, `platforms`, `cron`, `attachments`, `kanban*`, `channel_directory.json` and `telegram_update_receipts_*.json`. Copy `skills` with `cp -an`, so bundled skills stay the new install's. Then `chown -R bots:bots /home/bots/.hermes`.
4. Copy the old `TELEGRAM_BOT_TOKEN` line into the new `.env` with a script that never prints it.
5. `sudo systemctl enable --now <gateway-unit>`.
6. `hermes profile rename default <Name>` sets the display name. The canonical ID stays `default`.

- **Why the token last:** only one poller can hold a Telegram token. A second one, such as the gateway a test chat starts, fights the live bot and may take its messages.
- **Rollback:** until step 12, the old install stays on disk. Stop the new units and enable the old ones.
- **Expect:** the unit `active` as `bots`, and `Connected to Telegram (polling mode)` in `~/.hermes/logs/agent.log` within 30 seconds.

### 11. Memory caps

Measure first: `systemctl show <unit> -p MemoryPeak` after a few days of real use. On 2026-11-10 the gateway peaked at 703 MB. Set about twice the peak in a drop-in, which survives Hermes regenerating the unit:

```bash
sudo mkdir -p /etc/systemd/system/<gateway-unit>.service.d
printf '[Service]\nMemoryMax=1400M\n' | sudo tee /etc/systemd/system/<gateway-unit>.service.d/memory.conf
sudo systemctl daemon-reload && sudo systemctl restart <gateway-unit>
```

- **Why:** on a 4 GB server, a leak in one service should hit its own cap instead of squeezing the others and the tool servers. `MemoryMax` does not limit swap, so a leaking service can still use the 2 GB of swap first.
- **Expect:** `systemctl show <unit> -p MemoryMax` gives the new value in bytes, and every bot logs `telegram connected` again within a minute.

### 11a. Sandbox the gateway unit

The gateway runs the models and holds the Telegram tokens and the bots' Claude login, so it gets systemd's file-system and kernel protections in a drop-in, like the gates have. Try the settings first in a throwaway unit that does what the gateway does (a host write, a Podman sandbox with the vault mounted, DNS), then install:

```bash
envsubst '${HERMES_UID}' < generic/services/hermes-gateway-hardening.conf.template | ssh <host> 'f=$(mktemp) && cat > "$f" && sudo install -D -m 644 "$f" /etc/systemd/system/<gateway-unit>.service.d/hardening.conf && rm "$f" && sudo systemctl daemon-reload && sudo systemctl restart <gateway-unit>'
```

- **Why:** a bug in Hermes or an escape from its file tools would otherwise reach everything `bots` can write. With the drop-in, the rest of the file system is read-only to the gateway, its `/tmp` is its own, and it can't load kernel modules, change kernel settings or the clock.
- **The `-` paths:** the drop-in lists the tool servers' log folders as `-/var/log/hermes-guard -/var/log/hermes-security`. systemd makes a `-` path writable only if it exists when the unit starts, and a tool server that cannot append to its audit log refuses every call while the unit says `active`. So [`gateway-logdirs.sh`](../../generic/bootstrap/gateway-logdirs.sh) makes the folders at the start of the `gateway` step (`hermes-security` only with `ENABLE_SECURITY=yes`). It never restarts anything itself. A full run restarts a running gateway in the `tools` step, after the folders exist; a partial run that skips `tools` leaves the old sandbox, so the script prints `RESTART NEEDED` and `install-check.sh` fails (`the running gateway's sandbox can write …`) until the owner restarts the unit in a quiet moment with no coder job running. The drop-in keeps the `-` so a server without the security bot still starts.
- **Left out:** `NoNewPrivileges`, `ProtectHostname`, `PrivateDevices`, `RestrictNamespaces` and `PrivateUsers` break the rootless sandbox. The template says why for each.
- **Expect:** `systemd-analyze security <gateway-unit>` drops from 9.2, and every bot logs `telegram connected` again within a minute. A write by `bots` outside its paths fails with `Read-only file system`, not `Permission denied`.

### 12. Remove the old install

Check first that nothing refers to the old user: `grep -l User=hermes /etc/systemd/system/*.service` finds only the old gateway, and `HERMES_BOT_USERS` in `/etc/hermes-sandbox-firewall.env` lists only `bots`. Then, with `<old-unit>` the old gateway (`hermes-gateway-<hash>.service` with `User=hermes`):

```bash
sudo loginctl disable-linger hermes; sudo loginctl terminate-user hermes
sudo systemctl cat <old-unit>   # lists any drop-in folder; remove it too
sudo systemctl disable --now <old-unit> && sudo rm /etc/systemd/system/<old-unit> && sudo systemctl daemon-reload
sudo docker ps -a --filter ancestor=nousresearch/hermes-sandbox:desktop   # the old sandbox containers
sudo docker rm <container>... && sudo docker rmi nousresearch/hermes-sandbox:desktop
sudo userdel -r hermes
```

`userdel -r` deletes the home with the old Claude login and drops the user from the `docker` and `tailscale-local` groups. The `bots` install has its own copy of the image under rootless Podman, so removing Docker's copy does not touch it.

- **Why:** the stopped install kept a second Claude login and a `docker` group member, which is root-equivalent, on the server for no use.
- **Expect:** `ls /home` shows `bots` and `opsadmin`; `getent group docker tailscale-local` lists only `opsadmin`; disk use fell from 19G to 11G.
- **No rollback after this.** Moving back would mean a fresh install.

## Verify

Run a command through Hermes, as the user, with the token line still commented out:

```bash
hermes chat --oneshot -q 'Use your terminal tool to run exactly: id -u; cat /proc/self/uid_map; ls -ld /vault /inbox; touch /vault/x; ls -l /var/run/docker.sock'
```

Avoid `rm` in the command: Hermes' approval refuses it as a dangerous delete in a one-shot chat. Then, from the Mac, with the sandbox running (`podman start` it as the user if it shows `Exited`) and AirPlay Receiver on:

```bash
ssh <host> 'cd / && bash -s bots <mac-tailscale-ipv4> <mac-tailscale-ipv6>' < generic/bootstrap/sandbox-network-test.sh
```

| Check | Expect | Result (2026-11-08) |
|---|---|---|
| A command through Hermes | Runs; UID 0 inside, mapped to `bots` | Passed |
| Limits and mounts | Memory `1610612736`, network `slirp4netns`, `/vault` read-only, `/inbox` writable, no Docker socket | Passed |
| A write to `/inbox` from the sandbox, then a delete | Both work; the file shows as owned by `bots`, mode `644` | Passed |
| A real note from the bot | The gate admits it (`auto: note … from <bot>`) | Passed |
| Decoy files in `~/.claude-bots` and `~/.hermes`, as in [phase 2](02-hermes-install.md) Verify | The sandbox's shell finds neither folder; `read_file` says `File not found`; `/etc/hostname` (control) reads | Passed |
| Telegram | The bot answers `id -u` with `0` | Passed (owner) |
| Real reboot | Firewall, gateway and `notes-gate` active as before; no failed units; socket `750 tailscale-local` | Passed |

The 2026-11-05 run with a test user also passed: a 1.8 GB buffer in the 1.5 GB sandbox was killed (exit `137`), and a stopped sandbox restarted on the next command.

The runs in this table and below predate `docker_network: false`: the sandbox now has no network at all ([14](14-chief.md)).

**Break it: files.** As the bot's user (tested 2026-11-05 with a test user):

| Attempt | Result |
|---|---|
| Read `hermes`'s `.env`, home and Claude login | Denied |
| `docker ps` | Denied |
| Container mounting `/home/hermes`, also with `--privileged` | Refused |
| Container reading `/etc/shadow` through a mount of `/etc` | Denied |
| Container mounting the Docker socket | The file appears, owned by `nobody`, and `curl` cannot connect |

**Break it: network.** The test script, 2026-11-08, all rows passed:

| From | Target | Result |
|---|---|---|
| Sandbox and host | The Mac, port 7000, IPv4 and IPv6 | No answer |
| Sandbox and host | Server SSH: Tailscale, public, Docker addresses, Tailscale IPv6 | No answer |
| Sandbox and host | Hetzner metadata; a Docker sandbox | No answer |
| Sandbox and host | Internet, IPv4 and IPv6; DNS | Work |
| Host | Own loopback, a random port | Open |
| Host | Server SSH on loopback | No answer |
| Mapped ID | Own loopback, a random port; metadata; the Mac | No answer |
| Sandbox | Its own loopback, and the host's loopback and SSH through slirp | Refused |
| Host | `tailscale status`, `tailscale nc` to the Mac | Denied |

The script counts each blocked row's packets at the rule, so a silent target reads `UNPROVEN`, not `blocked`. With the rule off, the bridge firewall's counters barely move, because this traffic never crosses a bridge.

| Bypass, as the bot user on the host | Without steps 5 and 6 | With them |
|---|---|---|
| Host-network container as UID 1000, to metadata | Replied | No reply |
| Mapped UID 1 through `podman unshare`, to metadata | Replied | Blocked |
| `tailscale nc` to the Mac | Replied | Denied |
| `tailscale status` | Listed the tailnet | Denied |

On 2026-11-10, a request to `169.254.169.254` from a host process as `bots` timed out. The `HERMES-BOT-USERS` rule drops `169.254.0.0/16` for that user, and the gateway runs as `bots`, so tools Hermes runs inside it, such as web fetches, are blocked too. No control run (the same request as `opsadmin`) or drop-counter reading was recorded. The MCP tool servers run as `aws-collector` and `github-collector`, outside this rule.

### What was not tested

- **Bot Mode's `message_agent` between profiles** (phase 12). The other two-profile checks passed in phase 7.
- **What happens when a service reaches its memory cap.** The kernel should kill it inside its cgroup and systemd restart it; not provoked.
- **Why one reboot left `/run/tailscale` as `750` with group `root`.** Nothing was logged. Every boot since, with `chgrp` and `chmod` in one command, came up correct. If it recurs, see [troubleshooting](../troubleshooting.md).
- **DNS names.** The resolver exception lets a bot user look up names. With MagicDNS on, that may reveal tailnet device names, with no way to connect to them.
- **Other root services a bot user can ask to act.** Only Tailscale's socket was checked.
- **A service on a random loopback port** that a future package adds. The bot user's own processes could reach it.
- **A sandbox start after a reboot** with the helper replacement of 2026-11-30: only gateway restarts were tried.

## Capacity

| Measured | Amount |
|---|---|
| Disk: the `bots` install and its copy of the sandbox image | 5.9 GB |
| Disk free after the move, with the stopped `hermes` install still present | 18 GB |
| Memory: gateway after a reboot | 505 MB |
| Memory peak after two days, gateway (2026-11-10) | 703 MB |
| Disk used after removing the old install (2026-11-10) | 11 GB of 38 GB |
| Memory: Podman and `slirp4netns`, idle | About 30 MB |
| Sandbox cap | 1.5 GB, one at a time at full use |

More profiles share this install and gateway, so they cost memory, not disk (estimate).

## Undo

- **Step 12:** none; a fresh install.
- **Step 11a:** `sudo rm /etc/systemd/system/<gateway-unit>.service.d/hardening.conf`, then `sudo systemctl daemon-reload` and restart the gateway.
- **Step 11:** remove both `memory.conf` files, then `sudo systemctl daemon-reload` and restart the two units.
- **Step 10:** before step 12 only: stop and disable the `bots` units, re-enable the old gateway, and move the token back.
- **Step 8:** `sudo systemctl disable --now <gateway-unit>`, remove the unit and drop-in folders, `sudo systemctl daemon-reload`.
- **Step 7:** `sudo setfacl -x u:bots /srv/hermes-notes/inbox/<bot>`.
- **Step 6:** `sudo rm /etc/systemd/system/tailscaled.service.d/hermes-socket.conf`, `sudo systemctl daemon-reload` and `sudo chmod 0755 /run/tailscale`. The group can stay. Not tested.
- **Step 5:** remove the user from the list in `/etc/hermes-sandbox-firewall.env` and restart `hermes-sandbox-firewall`.
- **Steps 2 to 4:** `claude auth logout` with the user's `CLAUDE_CONFIG_DIR`, then `sudo loginctl disable-linger bots` and `sudo userdel -r bots`. Tested on the test users.
- **Step 1:** `sudo apt-get remove podman uidmap slirp4netns crun catatonit`. Not tested.

## Lessons

- **Root in a rootless container is the bot's user.** The kernel maps UID 0 inside to the user's ID outside, so a breakout gets that user's access, which is every profile's.
- **A firewall rule describes one setup.** The bridge rules still showed `active` while a rootless sandbox reached the Mac. Rerun the network table whenever the runtime changes.
- **A firewall can break the program it protects.** A Hermes update moved chats onto a loopback WebSocket, and the plugin uses a loopback relay; the block on all local addresses stopped both, with errors that named neither. The drop counter found it.
- **A client can start a server.** `hermes chat` starts a gateway when none runs, and that gateway uses any token it finds. Move secrets last.
- **Matching by user covers more, with limits.** It limits that user's processes on the host, which the bridge rules cannot do. It misses anything a root service does for the user.
- **Attack your own claim.** The rule passed every test written for it, and a review still found two ways around it. Each one worked on the first real try.
- **A lockout can come from a security fix.** Closing Tailscale's socket stopped `hermes-serve` on a boot. Reboot after any change to how a service starts, and check what depends on it.
- **Check what a test can fail on.** Run the same test with the rule off first, and use a control.
- **Docs and code can disagree.** The docs show `HERMES_DOCKER_BINARY=podman`, and the code ignores it without a warning.
