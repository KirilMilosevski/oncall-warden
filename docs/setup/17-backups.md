# Stage 2.3: backups and the restore drill

Status: backups on since 2026-11-20. One restore drill done on 2026-11-20, inspected in isolation. Drill time and results are under Verify.

## Goal

The whole server can be brought back after a lost disk, a bad update or a mistaken `rm`. Before this, only the vault was pushed to GitHub. The bots' state, the services, the users and every secret on the server existed in one copy.

Hetzner's automated backups keep 7 daily images of the server's disk, for 20% of the server price (about €1.30 a month on a CX23). They cover the local disk only. This server has no Hetzner Volumes (`hcloud volume list` is empty), so the backup holds everything.

A backup counts only once a restore has worked. The drill below makes a copy from the backup and inspects it, without letting the copy act as the live server.

## The isolation rule

**A copy of this server must never boot normally while the live one runs.** The disk holds live identities, and a booted copy would use them all at once:

| On the copy's disk | What a normal boot would do |
|---|---|
| The bots' Telegram tokens | Poll the same bots. Telegram hands each update to one poller only, so the live bots would miss messages |
| The alarm relay's AWS key | Receive and delete messages from the alarm queue, so the live `infra` would never see those alarms |
| `tailscaled.state` | Join the tailnet as the live server's node, and fight it for the same address |
| The GitHub token, the App key, both Claude logins | Run the scheduled jobs a second time: duplicate summaries, a second coder poll, extra model usage |

So the copy is inspected with its own OS never started:

1. It is created **powered off** (`--start-after-create=false`).
2. It boots once into **Hetzner's rescue system** (a small Linux loaded from the network), and the copy's disk is mounted read-only from there. (Mounting a crash-consistent ext4 disk replays its journal onto the copy's disk; the backup image itself is never written.)
3. It sits behind a **cloud firewall that drops all outbound traffic** and allows inbound SSH from the owner's IP only. This is the second wall: rescue mode applies to the next boot only, so a second reboot would start the real copy.

A Hetzner firewall with no outbound rules allows all outbound traffic. Adding any one outbound rule switches outbound to "drop unless allowed". The drill firewall has one rule that allows ICMP to `192.0.2.1`, a documentation address that leads nowhere. The firewall is stateful, so replies to the inbound SSH still pass.

## Steps

### 1. Enable backups (owner's token, or the console)

The owner creates a project API token (console: Security, API tokens, Generate API token, Read & Write) and pastes it at the hidden prompt of `hcloud context create <name>`. The token is never pasted into chat. The same result from the console is Servers, the server, Backups, Enable backups.

```bash
hcloud server enable-backup <server>
hcloud server create-image --type backup --description "first backup" <server>
hcloud image list --type backup
```

- **Expect:** a backup window (here `10-14` UTC) and one backup image with status `available`. The first one took 2 minutes 48 seconds and is 4.78 GB (the disk is 40 GB, mostly empty).
- The server keeps running while the backup is taken. The image is crash-consistent: what a sudden power cut would leave. SQLite and git both survive that.
- On the live server, hcloud is used only to enable backups and create them. No delete, rebuild, power or rescue action ever targets it.

### 2. The drill firewall

```bash
cat > fw.json <<EOF
[
  {"direction":"in","protocol":"tcp","port":"22","source_ips":["<HOME_IP>/32"],"description":"ssh from the owner only"},
  {"direction":"out","protocol":"icmp","destination_ips":["192.0.2.1/32"],"description":"any out rule turns outbound to drop-by-default"}
]
EOF
hcloud firewall create --name hermes-drill-isolate --rules-file fw.json
```

### 3. Create the copy, powered off, then rescue

```bash
hcloud server create --name hermes-drill --type cx23 --location fsn1 \
  --image <backup-image-id> --start-after-create=false \
  --firewall hermes-drill-isolate --ssh-key mac-<host>
hcloud server enable-rescue --ssh-key mac-<host> hermes-drill
hcloud server poweron hermes-drill
```

- The server type must have a disk at least as large as the backup's (40 GB here).
- The rescue system takes the project SSH key, so no root password is created or shown.
- **Expect:** `hcloud server describe hermes-drill` shows `rescue enabled: yes` before the power-on.

### 4. Inspect the disk

```bash
KH=$(mktemp)   # throwaway known_hosts: the rescue host key is new every time
ssh -o UserKnownHostsFile=$KH -o StrictHostKeyChecking=accept-new -i ~/.ssh/id_ed25519_<host> \
  root@<drill-ip> 'mount -o ro /dev/sda1 /mnt && ls /mnt/etc/hostname'
ssh ... root@<drill-ip> 'ROOT=/mnt bash -s' < tools/restore-inventory.sh > drill.inv
ssh <host> 'sudo bash -s' < tools/restore-inventory.sh > live.inv
diff live.inv drill.inv
ssh ... root@<drill-ip> 'git -c safe.directory="*" --git-dir=/mnt/srv/hermes-notes/vault/.git fsck --no-progress; echo fsck exit $?'
ssh ... root@<drill-ip> 'for d in /mnt/home/bots/.hermes/state.db /mnt/home/bots/.hermes/profiles/*/state.db; do
  python3 -c "import sqlite3,sys; c=sqlite3.connect(\"file:\"+sys.argv[1]+\"?immutable=1\", uri=True); print(sys.argv[1], c.execute(\"pragma integrity_check\").fetchone()[0])" "$d"; done'
```

`immutable=1` lets SQLite read a database on a read-only mount without its lock and journal files.

[`tools/restore-inventory.sh`](../../tools/restore-inventory.sh) lists what a restore must bring back: the users, the unit files and which are enabled, the git repos with their last commit (the vault and Hermes itself), the bots' SOUL and state files with sizes, and the secret files (env files, keys, tokens, both Claude logins, `tailscaled.state`) by path and size only. It never reads a secret's contents. It has no `set -e`, so a folder missing from a damaged copy shows up as missing lines instead of ending the list. The same script runs against the live server and against the mounted copy, and the diff is the result.

- **Expect:** no difference except sizes and commits that changed after the backup was taken.

### 5. Delete the copy and its firewall

```bash
hcloud server delete hermes-drill
hcloud firewall delete hermes-drill-isolate
hcloud server list; hcloud firewall list
```

- **Expect:** only the live server and its own firewall are left.
- Then remove the hcloud context (`hcloud context delete <name>`) and have the owner delete the API token in the console. A Read & Write token can delete the live server.

## A real restore

When the live server is lost, the backup becomes the new server, and nothing else may hold its identities. **Backups belong to their server: deleting a server deletes its backup images with it** ([Hetzner FAQ](https://docs.hetzner.com/cloud/servers/backups-snapshots/faq/)). Never delete the broken server before the restore is proven.

1. **Power the broken server off, don't delete it:** `hcloud server poweroff <server>`. Two servers with the same Telegram tokens and Tailscale node must never both run.
2. **Pick the image and protect it.** `hcloud image list --type backup`. If the restore goes to a new server, or the broken disk might still be needed, turn the chosen backup into a snapshot first: `hcloud image update <image-id> --type snapshot`. A snapshot is kept on its own, billed per GB a month, and survives the old server's deletion.
3. **Restore**, one of:
   - **Rebuild in place** (console: the server, Backups, the image's menu, Rebuild). It keeps the IP and the firewall, and wipes the current disk. If that disk may hold anything newer than the backup, take a snapshot of it first (`hcloud server create-image --type snapshot <server>`).
   - **A new server** from the image: `hcloud server create --name <name> --type cx23 --location fsn1 --image <image-id> --firewall <firewall> --ssh-key mac-<host>`. Without `--ssh-key`, Hetzner makes a root password and hcloud prints it.
4. Boot it normally. Tailscale reconnects with the old node identity, so the tailnet address and `ssh <host>` stay the same (expected from the node key on the disk; not tested, because the drill never booted a copy).
5. Run `install-check.sh` and check that a bot answers in Telegram.
6. Anything written after the backup is gone. The vault's GitHub copy can be newer: compare `git log -1` in `/srv/hermes-notes/vault` with the remote.
7. On a new server, turn backups on and take one at once: `hcloud server enable-backup <new>`, then `hcloud server create-image --type backup <new>`. A new server starts with backups off, and the old server's backups go when it is deleted.
8. Only once the new server passes its Verify checks and has its own backup, delete the old one, then the snapshot when it is no longer needed. After a rebuild in place there is no old server: its backups stay, and only the snapshot is left to delete.

## Verify

Drill on 2026-11-20, from the first backup (image of 10:36 UTC). Clock started at the create command, as if the live server had just been lost.

| Time (UTC) | Step | Result |
|---|---|---|
| 10:39:56 | `server create` from the backup, powered off, drill firewall attached | Created in 29 s, `status=off`, one firewall |
| 10:40:31 | `enable-rescue`, `poweron` | `rescue=true` before the power-on |
| 10:41:04 | SSH as root into rescue | Debian 13 rescue, disk `sda1` 37.9 GB ext4 |
| 10:41:24 | Mount read-only, inventory | `/mnt/etc/hostname` is the live server's name; mount is `ro` |
| 10:41:41 | `diff live.inv drill.inv` | Identical, 82 lines |
| 10:41:56 | Integrity | Vault `git fsck` exit 0, 48 commits; the three Hermes `state.db` files pass `pragma integrity_check` (140, 496 and 2 messages) |
| 10:43:18 | Delete server and firewall (done 10:43:33) | Only the live server and `<firewall>` left; the drill's IPs went with it |

**Drill time: 2 minutes from "restore it" to "copy inspected"**, with a backup already there. Counting the first backup as well, it was 5 minutes 8 seconds. The copy existed for 3 minutes 37 seconds, at a cost of about one cent (Hetzner bills each started hour).

What the inventory covered: 9 users (`opsadmin`, `bots`, `claude-runner`, `aws-collector`, `github-collector`, `coder-gate`, `notes-gate`, `hermes-heartbeat`, `root`), 10 unit files and 18 enabled links (gateway, AWS and GitHub tools, notes gate, coder gate, sandbox firewall, `hermes serve`, Tailscale, UFW, Docker and Podman), `bots` lingering, the vault at the same commit, Hermes at the same commit, every SOUL and state file at the same size, and 13 secret files (env files, the App key, the bots' Claude login, `tailscaled.state`) at the same size. The review found that the drill's version of the script missed three secret files in `/etc`: the relay's AWS key, the GitHub token and the coder's Claude login (`/etc/credstore/claude-token`). The heartbeat's ping URL is not placed on the server yet, so it was not missed. Their folders came back with every other file in them the same size, but those files were not compared one by one. The script now lists them. The 2.5 drill found one more it missed, the vault's GitHub deploy key in `/var/lib/hermes-notes/.ssh/`, which is listed now too: 17 secret files on the live server on 2026-11-20. The backup was 3 minutes old, so nothing had changed in between.

The live server kept running throughout: all six main units `active` after the drill.

### Break it: egress from the copy

The test: from the copy, reach the outside world as the bots would. Guess first: which of these get through a firewall with one harmless outbound rule?

| Try | Result |
|---|---|
| HTTPS to a Telegram API address | Timed out after 6 s |
| HTTPS to SQS in `eu-central-1` | Timed out after 6 s |
| HTTPS to `api.telegram.org` over IPv6 | Timed out after 6 s |
| `ping 1.1.1.1`, DNS to `1.1.1.1` and `8.8.8.8` | 100% loss, timed out |
| DNS through Hetzner's resolvers (`185.12.64.1`, `185.12.64.2`, `2a01:4ff:ff00::add:1`) | **Answered** |

Hetzner's own recursive resolvers stay reachable through a drop-all outbound firewall (observed here; not stated in Hetzner's firewall docs). A copy can still look up names, but it cannot connect to anything it finds. None of the four risks above works over DNS alone.

Without the outbound rule, the firewall would have allowed every outbound connection. Had the copy then booted its own OS (a second reboot after rescue, or creating it without `--start-after-create=false`), the gateway would have started polling both bots' Telegram updates, the relay would have taken alarms off the queue, and `tailscaled` would have joined the tailnet as the live server.

### What was not tested

- **Booting the copy.** Its OS never ran, so this drill shows the data came back, not that the services start. Plan item 2.5 boots a copy, behind this same firewall, to test `hermes update`.
- **A restore without the live server to compare against.** In a real loss there is no `live.inv`. The list under Verify is then the checklist.

## Undo

```bash
hcloud server disable-backup <server>
```

Disabling deletes every backup image of that server. Keep them until a rebuild from scratch is proven: a CI job that builds a throwaway server from the repo and passes its checks ([19](19-rebuild-drill.md)).

## Lessons

- **A backup is a claim until a restore proves it.** Two minutes of drill turned "Hetzner says it has an image" into "the vault, the bots' state and 13 secret files came back with the same byte counts".
- **A copy of a server carries its identities.** Tokens, keys and the Tailscale node key are on the disk, so a restored copy is the live server in every way the outside world can see. Restore it cut off, or turn the original off first.
- **Read the default before trusting a deny rule.** A Hetzner firewall with no outbound rules allows everything out, and a drop-all firewall still lets DNS to Hetzner through. Both were checked here by trying, not by reading the console.
- **Know what a delete takes with it.** Hetzner backups are deleted with their server. A restore plan that starts with "delete the broken server" deletes the backup it means to restore. Power off first, convert the image to a snapshot, and delete last.
- **Inspect without booting.** Rescue mode plus a read-only mount looks at the data while the copy's own OS stays off, which is the safest way to check any disk that holds live credentials.
