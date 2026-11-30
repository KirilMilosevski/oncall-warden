# Phase 3: Telegram gateway

Status: done, with the gaps listed under [What was not tested](#what-was-not-tested). The bot built here, `chief` (the default profile, shown as Chief of Staff), runs as the `bots` user; [phase 4](04-separate-users.md) moves it and replaces step 6 for that user. The desktop app backend (`hermes serve`) that this phase also set up was removed on 2026-11-20 ([decisions](../decisions.md#desktop-backend-removed-2026-11-20)).

## Goal

One Telegram bot answers only the owner and returns after a reboot with no manual step. Sandboxes on Docker bridge networks cannot reach the server, private networks or other Tailscale devices. A rootless Podman sandbox needs the per-user rule in [phase 4](04-separate-users.md).

Versions used (2026-11-04): Hermes v0.22.6. Check the [Telegram](https://hermes-agent.nousresearch.com/docs/user-guide/messaging/telegram), [security](https://hermes-agent.nousresearch.com/docs/user-guide/security) and [multi-gateway](https://hermes-agent.nousresearch.com/docs/user-guide/multi-profile-gateways) pages before a rebuild. The same pages ship in the install under `~/.hermes/hermes-agent/website/docs/`, matching the installed version.

```mermaid
flowchart LR
  P["Phone"] --> TG["Telegram"]
  subgraph Host["Server, user hermes"]
    G["hermes-gateway service"]
    F["hermes-sandbox-firewall<br/>server, private networks, tailnet"]
  end
  subgraph S["Docker sandbox"]
    T["Bot commands"]
  end
  G -- "polls, outbound only" --> TG
  G -- "docker exec" --> T
  T -. "dropped" .-x F
```

## Steps

All commands run from the Mac. Secrets go through [`generic/bootstrap/set-secret.sh`](../../generic/bootstrap/set-secret.sh) in a separate terminal tab, never through `tools/live.sh`, never in chat. It reads the value silently and sends it over stdin, so it stays out of history, process lists and logs. It refuses values holding a space, `#`, quote, backslash or `$`, which `.env` parsing would change, and leaves `.env` untouched if it cannot read the file.

### 1. Protect the Telegram account

Telegram: **Settings → Privacy and Security**. Turn on **Two-Step Verification** and end unknown sessions under **Devices**.

- **Why:** the allow-list trusts a numeric ID, so whoever holds the account counts as the owner. Bot chats are not end-to-end encrypted, so no secrets or user data go through them.

### 2. Create the bot

In **@BotFather** (blue tick): `/newbot`, a display name, then a username ending in `bot`. Usernames are public and unique, so add random characters and leave out project names. Then `/setjoingroups` → **Disable**. Open the bot's chat, tap **Start** and send `hi`.

### 3. Place the token

```bash
bash generic/bootstrap/set-secret.sh <host> bots TELEGRAM_BOT_TOKEN
```

**Expect:** `stored TELEGRAM_BOT_TOKEN: 1 line, mode 600, owner bots`. A leaked token is cancelled with `/revoke` in BotFather.

### 4. Find the owner's numeric ID

```bash
ssh <host> 'sudo -H -u bots python3 -' < generic/bootstrap/telegram-whoami.py
```

- **Why this way:** no third-party "ID bot" learns anything, and the check also proves the token works. The script prints only the bot's public username and the senders' IDs.
- **Expect:** the bot's username, `waiting messages: 1` or more, and one ID. `0` means the message went to another bot, or is older than Telegram's roughly 24-hour limit, so compare the username and send it again.
- It works only while the gateway is stopped, because Telegram allows one poller per token.

Add it to the instance file as `TELEGRAM_ALLOWED_USERS=<numeric-id>`.

### 5. Allow-list and silence for strangers

```bash
source instances/<name>/<name>.env
ssh <host> "sudo -u hermes -i hermes config set TELEGRAM_ALLOWED_USERS $TELEGRAM_ALLOWED_USERS"
ssh <host> 'sudo -u hermes -i hermes config set unauthorized_dm_behavior ignore'
ssh <host> 'sudo -u hermes -i hermes config set gateway.auto_multiplex_migration false'
```

- **Why `ignore`:** the default is `pair`, which answers strangers with a pairing code. That reveals a live bot and adds an approval route this setup does not use.
- **Why the third key:** it asks Hermes not to merge profiles into one gateway on its own. It is not enough alone: creating a profile still logged `[MULTIPLEX] Now serving profile`, because `gateway.multiplex_profiles: true` wins. Separate Linux users are the real answer; see [decisions](../decisions.md#telegram-gateway-and-desktop-backend).
- The first key lands in `.env`, the others in `config.yaml`.

### 6. Gateway service

```bash
ssh <host> 'HERMES_USER=hermes bash -s' < generic/bootstrap/gateway-refresh.sh
ssh <host> 'sudo loginctl enable-linger hermes'
ssh <host> 'systemctl list-unit-files "hermes-gateway*" --no-legend'
ssh <host> 'systemctl cat <gateway-unit>'
ssh <host> 'sudo systemctl start <gateway-unit>'
```

- **Why a system service:** it starts at boot with nobody logged in. `hermes` has no sudo, so `opsadmin` runs the script, which needs root to write the unit.
- **Why a template and not `hermes gateway install`:** Hermes' own installer needs root to run the program in `hermes`'s home, and `hermes` can rewrite that program, so its code would run as root. [`gateway-refresh.sh`](../../generic/bootstrap/gateway-refresh.sh) writes the same kind of unit from a template in the script; only systemd, as `User=hermes`, runs Hermes. Do not run `hermes gateway install`, `start`, `restart` or `uninstall` with `sudo`; use `systemctl`.
- **Unit name:** `hermes-gateway-<hash>`, the name Hermes gives a unit for a home that is not root's, with a `hermes-gateway.service` alias that the CLI looks for ([why the alias](02-hermes-install.md#why-the-alias)).
- **Why linger:** Hermes' own installer turned it on for cron and Kanban workers; the script does not.
- **Seen on a real server:** the unit from the template, on 2026-11-29, for the `bots` user of [phase 4](04-separate-users.md) (active, connected to Telegram, clean stop). It was not run for a `hermes` user; the Expect line below for that user was seen with the unit Hermes' installer wrote.
- **Expect:** `active`, `User=hermes`, and `Connected to Telegram (polling mode)` in `~/.hermes/logs/gateway.log`, about 15 seconds after start.

### 7. Keep sandboxes off the server and the tailnet

```bash
ssh <host> 'sudo tee /usr/local/sbin/hermes-sandbox-firewall >/dev/null && sudo chmod 755 /usr/local/sbin/hermes-sandbox-firewall' < generic/bootstrap/sandbox-firewall.sh
ssh <host> 'sudo tee /etc/systemd/system/hermes-sandbox-firewall.service >/dev/null && sudo systemctl daemon-reload && sudo systemctl enable --now hermes-sandbox-firewall' < generic/services/hermes-sandbox-firewall.service
ssh <host> 'sudo mkdir -p /etc/systemd/system/docker.service.d && sudo tee /etc/systemd/system/docker.service.d/hermes-sandbox-firewall.conf >/dev/null && sudo systemctl daemon-reload' < generic/services/hermes-sandbox-firewall-docker.conf
ssh <host> 'sudo systemctl restart docker'
```

- **Why:** a default Docker bridge can reach the host, the Hetzner metadata address and every device on the tailnet, including the Mac. The public internet stays open for package installs and web tools.
- **Why `mangle PREROUTING`:** traffic to the server's own addresses never passes `FORWARD`, and Tailscale's `ts-forward` chain accepts everything leaving through `tailscale0`. A rule before routing covers both and does not depend on the order of those chains. [The script](../../generic/bootstrap/sandbox-firewall.sh) has the details, including the per-user rules for rootless sandboxes in [phase 4](04-separate-users.md).
- **Why the Docker drop-in:** `Before=docker.service` only sets the order, so Docker would start without rules if the firewall failed at an unattended reboot. The drop-in makes Docker check that the rules exist and refuse to start otherwise. Restarting Docker also ends any sandbox that opened a connection before the rules existed.
- **Expect:** `sudo iptables -t mangle -S PREROUTING` lists two jumps to `HERMES-SANDBOX`, above any other rule.

## Verify

Connection test used from the sandbox and in the table below: `timeout 4 bash -c "exec 3<>/dev/tcp/<address>/<port>"`, run with `docker exec`.

```bash
ssh <host> 'systemctl is-active <gateway-unit>; pgrep -u hermes -fc "gateway run"'
```

| Check | Expect | Result (2026-11-04) |
|---|---|---|
| Owner messages the bot | Reply; `agent.log` shows `model=sonnet` | Passed |
| A command from Telegram | Runs in the container: `agent.log` shows `docker environment ready` | Passed |
| `env \| grep -c TELEGRAM` in the sandbox | `0`, through the bot and through `docker exec` | Passed |
| Token-shaped strings under `~/.hermes`, excluding code and sandboxes | Only `.env`; none in the journal | Passed |
| ID check while the gateway runs | HTTP `409`, then the gateway carries on | Passed |
| Real reboot, twice | The gateway back, one gateway, nobody logged in | Passed |
| First message after a reboot | Reply | Passed |

**Break it: profile isolation.** Make a throwaway profile, put fake values in it, then read across. `hermes -p` is not needed: Linux decides by user, not by profile.

```bash
ssh <host> 'sudo -u hermes -i hermes profile create isotest'
ssh <host> 'sudo -u hermes bash -c "umask 077; echo FAKE_SECRET=canary >> /home/hermes/.hermes/profiles/isotest/.env"'
ssh <host> 'sudo -u hermes grep FAKE_SECRET /home/hermes/.hermes/profiles/isotest/.env'
ssh <host> 'sudo -u opsadmin cat /home/hermes/.hermes/profiles/isotest/.env'
ssh <host> 'sudo -u hermes -i hermes profile delete isotest -y'
```

| From | Result |
|---|---|
| `hermes`, either direction between profiles | Reads the file |
| `hermes`, the running gateway's `/proc/<pid>/environ` and the real `.env` | Readable (tested with `test -r`; nothing printed) |
| `opsadmin`, not using `sudo` to become `hermes` | `Permission denied` |
| Bot shell and `read_file` | Profiles folder absent; `File not found` or `Access denied` |

**Break it: sandbox network.** From inside the container, with `docker exec`:

| Target | Result |
|---|---|
| Internet (`1.1.1.1:443`) | Reachable |
| The Mac's Tailscale address, port 7000 (AirPlay) | Blocked |
| Host SSH, on the Tailscale, Docker and public addresses | Blocked |
| Hetzner metadata (`169.254.169.254`) | Blocked |
| DNS lookup; `pypi.org` over HTTPS through the bot | Work |

Without step 7, the Mac, host SSH and metadata rows are all reachable. The Mac, host SSH, metadata and DNS rows, plus a connection to a public address, were tested again after a real reboot, and a bot command ran in a new sandbox. At boot the firewall finishes before Docker starts. The gateway process does not start on a Docker bridge, so the rules do not touch it.

| Firewall stopped or restarted | Result |
|---|---|
| Metadata address, firewall stopped | Answers; blocked again after `start` |
| Sandbox connection to host SSH, firewall stopped throughout (control) | Stays alive |
| The same connection, firewall started while it is open | Goes dead |

**Break it: firewall missing.** Stop `hermes-sandbox-firewall`, then `sudo systemctl restart docker`.

| Check | Result |
|---|---|
| Docker | `failed`, `status=2/INVALIDARGUMENT` from the check |
| Gateway | Stays active |
| A bot command | The bot answers and reports `'docker version' failed`. It does not run the command on the host |

Restore with `sudo systemctl start hermes-sandbox-firewall`, `sudo systemctl reset-failed docker docker.socket` and `sudo systemctl start docker`. The bot's next command ran normally.

### What was not tested

- **A second Telegram account has not messaged the bot.** The owner skipped this. `gateway/run_inbound.py` returns before any agent turn for an unauthorized user and `unauthorized_dm_behavior` is `ignore`, so the expected result is no reply and no model use. That is from reading the code. Run it by having anyone message the bot, then check `gateway.log` for an inbound message or a reply to them.
- **A message sent during a reboot.** The log shows the drop on start (`drop_pending_on_cold_boot: true`), and a message waiting before the first start was dropped. No message was sent during the reboot window.
- **`hermes update` with these units.** The gateway unit pins tool paths such as the Node version, and `hermes gateway status` run as `hermes` does not recognize it. Check both at the first update.
- **The bot group chat.** Built and tested in phase 7, when two bots shared one group. Since stage 3.1 there is one bot; `generic/bootstrap/chief-config.sh` still sets `telegram.require_mention`. Leave `TELEGRAM_GROUP_ALLOWED_CHATS` unset: it would authorize every member of the group. `TELEGRAM_ALLOWED_USERS`, the owner's ID, covers groups too.
- **Two sandboxes reaching each other.** `br_netfilter` is not loaded, so traffic between containers on one Docker bridge skips these rules. The bots now run rootless sandboxes, which share no bridge. Tested in phase 7: each slirp4netns sandbox has its own namespace with the same address, `10.0.2.100`, so a second sandbox was not reachable, and slirp4netns refused the host's loopback (`10.0.2.2`); the firewall drops the host's other addresses.
- **IPv6 from a sandbox.** Docker bridges here have no IPv6, so the script has only IPv4 rules. Enabling IPv6 on a Docker network would need matching `ip6tables` rules.
- **Tools Hermes runs in the gateway process.** They are outside this firewall. Since phase 4 the gateway runs as `bots` under the per-user rule, and a request to the metadata address as `bots` timed out (2026-11-10, [phase 4](04-separate-users.md), Break it: network).
- **The Undo steps,** except the throwaway profile's removal and stopping and starting `hermes-sandbox-firewall`.

## Undo

- **Step 7:** `sudo systemctl disable --now hermes-sandbox-firewall` removes the rules. Then `sudo rm /etc/systemd/system/docker.service.d/hermes-sandbox-firewall.conf /etc/systemd/system/hermes-sandbox-firewall.service /usr/local/sbin/hermes-sandbox-firewall` and `sudo systemctl daemon-reload`. Remove the drop-in, or Docker refuses to start.
- **Step 6:** `sudo systemctl disable --now <gateway-unit>`, then `sudo rm /etc/systemd/system/<gateway-unit>.service`, `sudo systemctl daemon-reload` and `sudo loginctl disable-linger hermes`.
- **Step 5:** delete `TELEGRAM_ALLOWED_USERS` from `.env` and `unauthorized_dm_behavior` from `config.yaml`.
- **Steps 2 and 3:** `/revoke` or `/deletebot` in BotFather, and delete the token line from `.env`.

## Lessons

- **An allow-list and stranger handling are separate settings.** One decides who the bot obeys, the other what everyone else sees.
- **Polling means no inbound port.** The gateway calls out to Telegram, so the bot adds nothing to the server's attack surface from the internet.
- **Telegram allows one poller per token.** A second one gets HTTP `409`, which is why the ID script needs the gateway stopped and why a stray gateway collides with the service.
- **A cold start drops queued messages** by design, so old instructions never run. Resend anything sent around the 04:00 UTC reboot, and keep scheduled jobs away from that time.
- **A profile is not a security boundary.** Linux checks the user, and all profiles share `hermes`; mode `600` only keeps other users out. Separation needs separate Linux users.
- **The sandbox's boundaries are separate.** Its mount list protects files, and a default Docker network also reaches the host and every Tailscale device, so test each boundary on its own.
- **Service order is not a requirement.** `Before=` says what runs first, not that it must succeed. A security unit needs a check on the service it protects, and the failure path needs its own test.
- **Connection tests only cover new connections.** A rule can allow open ones through while every fresh probe looks blocked, so test a connection that was already open.
- **The bot acts on what it is sent.** An `ssh` command pasted into the chat was run by the bot, and failed only because it ran inside the sandbox. Send host commands to a terminal, not to the bot.
- **Read a generated unit before starting it,** and search for files owned by the wrong user after running a tool as root.
- **`gateway.log` stores the start of each message,** along with the sender's name and ID.
