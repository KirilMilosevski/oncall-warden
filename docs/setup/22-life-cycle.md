# Upgrade, data backup and uninstall

## Goal

The three things a server needs after its install, each one command from the Mac:

| Command | What it does |
|---|---|
| [`upgrade.sh`](../../generic/bootstrap/upgrade.sh) `<host> <instance-file>` | moves Claude Code and Hermes to the versions pinned in the instance file, then runs `install-check.sh` |
| [`data-backup.sh`](../../generic/bootstrap/data-backup.sh) `<host> <instance-file> backup <folder>` | copies the data a rebuild cannot make again to an archive on the Mac |
| `data-backup.sh <host> <instance-file> restore <file>` | puts that data back onto a server built with `bootstrap-all.sh` |
| [`uninstall.sh`](../../generic/bootstrap/uninstall.sh) | removes Hermes and everything this repo installed for it, and keeps the server's hardening |

```mermaid
flowchart LR
  pins[change the pins<br/>in the instance file] --> drill[rebuild drill<br/>with the new pins] --> backup[data backup] --> upgrade[upgrade.sh] --> check[install-check]
  lost[server lost] --> rebuild[bootstrap-all.sh<br/>and the owner's logins] --> restore[restore the data]
```

## Steps

### Upgrade

1. Set `CLAUDE_VERSION` and `HERMES_COMMIT` in the instance file to the new versions. `HERMES_COMMIT` is the commit of the latest stable release: `git ls-remote https://github.com/NousResearch/hermes-agent 'refs/tags/<tag>^{}'`.
2. Run the rebuild drill with them ([19](19-rebuild-drill.md)).
3. Take a data backup (below).
4. Run `generic/bootstrap/upgrade.sh <host> <instance-file>`.

`hermes update` can only go to the latest stable release, so `upgrade.sh` refuses, before it changes anything, when `HERMES_COMMIT` is a different commit. A running gateway is stopped for the update and started after, and the gateway unit is refreshed with [`gateway-refresh.sh`](../../generic/bootstrap/gateway-refresh.sh). `hermes update --backup` also keeps a zip of the bots' Hermes folder on the server.

### Update to a release

Moves a running server's scripts, tool servers and bots' jobs to a newer release of this repo. Not the same as the upgrade above, which moves Claude Code and Hermes.

1. Unpack the new release next to the old one ([install.sh](../../install.sh)), or `git pull`. Copy your instance file in.
2. Run `generic/bootstrap/bootstrap-all.sh <host> <instance-file>` again. Every step is safe to run again, and it reinstalls every script.
3. **Existing cron jobs keep their old prompt and schedule.** The setup scripts create a job only when its name is missing, because you may have edited one on purpose. To set every job to this release's schedule and prompt, add `CONVERGE=yes` to the same command: `CONVERGE=yes generic/bootstrap/bootstrap-all.sh <host> <instance-file>`. Converge edits a job in place (`hermes cron edit`), so its run history stays; a job you added yourself is never touched. A prompt you changed by hand is overwritten, so copy it somewhere first.
4. Read the output: each job says `left unchanged` or `set to this release's schedule and prompt`.

`chief-setup.sh`, `infra-digest-setup.sh` and `security-setup.sh` take it directly too: `converge` as a last argument, or `CONVERGE=yes` for the security script.

### Data backup and restore

```bash
generic/bootstrap/data-backup.sh <host> <instance-file> backup ~/Backups/hermes
```

What the archive holds: the bots' Hermes folder (sessions, memories, skills, `SOUL.md`, the state database), the vault working copy with its history, and the notes state. What it leaves out: Hermes' code, environments, tools and plugins, logs, and every place Hermes documents a secret, in every profile: `.env` and its `.env.bak-*` copies, `auth.json` and its copies, `.op.env`, `mcp-tokens/`, `pairing/`, Hermes' update snapshots and backups, a profile's own `home/`, and the vault's deploy key. The scanner's ignore list (`/etc/hermes-scanner/ignore.txt`) is in the archive (restore it onto a server that has the scanner, or its group falls back to a number); its tools and databases are not, and `uninstall.sh` removes the scanner user, its state, its three tools and its firewall rules. Hermes' `cache/` stays in, except the package-manager caches (`cache/pnpm`, `cache/uv`): they held 160 MB after one upgrade and Hermes refills them; the images and documents in `cache/` are lasting data. The gateway is stopped while the files are read, so the database is not copied mid-write. The archive is written with mode 600 and holds chats: keep it on an encrypted disk.

A restore goes onto a server rebuilt with `bootstrap-all.sh` and the same `HERMES_USER`. tar gives each file back to its owner by name, so the users the rebuild made own their files again. The owner then places the tokens and logins again, as for any rebuild ([ORDER.md](ORDER.md), step 4).

This backup and a rebuild together replace Hetzner's image backups ([17](17-backups.md)) once a restore of the live server's data has worked. Turning those off is the owner's call: it saves about €1.30 a month, and the rebuild takes longer than restoring an image.

### Uninstall

```bash
cat <instance-file> generic/bootstrap/uninstall.sh | ssh <host> 'bash -s -- --yes-remove <hostname>'
```

The hostname typed as the confirmation must match the server's own, so a command meant for a test server cannot run on the live one by a wrong alias. It removes the services, the bots' and tool users with their homes, `/usr/local/lib/hermes-*`, `/etc/hermes-*`, the vault and notes state, and the sandbox firewall (its unit's stop removes its iptables chains). It keeps `opsadmin`, SSH, automatic updates, Docker and Podman, and Tailscale. It ends by listing any file still named `hermes*` or `notes-gate*`, and fails if there is one.

## Verify

The rebuild drill drills the whole cycle with `DRILL_UPGRADE_FROM` ([19](19-rebuild-drill.md)):

```bash
tools/live.sh 'DRILL_UPGRADE_FROM="CLAUDE_VERSION=2.1.328 HERMES_COMMIT=ae2a81ccc00e9b7c06301523e5bb09608397149c" HCLOUD_TOKEN="$(security find-generic-password -s hermes-ops-hcloud-ci -w)" tools/ci-drill.sh'
```

Drill 9, 2026-11-22, passed on its sixth attempt in 1,508 s. Run 1 installed Claude Code 2.1.328 and Hermes v0.23.2. `upgrade.sh` moved them to 2.1.330 and v0.23.3, and every check passed. Run 2 changed nothing. The backup was 928 KB (443 entries, no secret or code). `uninstall.sh` left nothing named `hermes*`. Run 3 rebuilt the server, and the restore brought a marker file back, owned by `bots`. The first five attempts found the bugs the lessons below describe.

Not covered: a restore of the live server's real data, the coder's removal (the drill server has no coder), and the steps after the logins (a running gateway during the upgrade and the backup).

## Undo

- An upgrade: restore the data backup onto a server rebuilt with the old pins. Hermes refuses to move back over state a newer version wrote.
- An uninstall: `bootstrap-all.sh`, then the restore.

## Lessons

- **Drill the upgrade, not only the fresh install.** After an upgrade, Hermes wrote caches for code it had not run before, and the "second run changes nothing" check flagged them. A fresh install never shows that.
- **A data backup is defined by what it leaves out.** The first archive was 512 MB of Python environments and tools. Worse, Hermes' own update backups under `~/.hermes` copy the auth files (its docs say so), and the first exclude list would have carried them. The drill now lists what fills the archive and fails on any secret or code.
- **Destructive scripts need a confirmation that names the target.** `uninstall.sh` runs only with the server's own hostname typed, and it ends by proving nothing is left.
- **Check as the user who owns the file.** The restore's check ran as the admin, who cannot see into the bots' home (mode 700), so it failed every time on a correct server.
