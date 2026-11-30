# Phase 2: Install Hermes

Status: done. The commands below install Hermes as the Linux user `hermes`, as phase 2 ran them. The bots run as `bots`, installed the same way in [phase 4](04-separate-users.md), which removed the `hermes` install on 2026-11-10. To rebuild, follow [ORDER.md](ORDER.md): `install-hermes.sh` now installs the `bots` design directly.

## Goal

Hermes Agent runs on the server as a dedicated user without sudo, with its model coming from a Claude subscription through the `claude-subscription-directsdk` plugin (Sonnet for chats, Haiku for scheduled jobs). Every bot command and file tool runs in a Docker sandbox that cannot read the Claude login.

Versions used (2026-11-03): Hermes v0.22.6 (stable), Claude Code 2.1.317, plugin 0.3.4 (catalog pin `1b9102c`). The plugin needs Hermes 0.21.4 or newer; Haiku 5.5 needs Claude Code 2.1.293 or newer. Check the [plugin page](https://hermes-agent.nousresearch.com/docs/plugins/claude-subscription-directsdk) and the [Hermes docs](https://hermes-agent.nousresearch.com/docs) before a rebuild, because both change quickly.

```mermaid
flowchart LR
  subgraph Host["Server, user hermes"]
    H["Hermes process"] --> C["claude CLI, started by the plugin"]
    C --> L["~/.claude-bots/.credentials.json (600)"]
  end
  subgraph S["Docker sandbox"]
    T["terminal, read_file, execute_code"]
  end
  H -- "docker exec" --> T
  T -. "no mount, no socket" .-x L
```

## Steps

All commands run from the Mac as `opsadmin`. Steps 1 to 6 are scripted in [`generic/bootstrap/install-hermes.sh`](../../generic/bootstrap/install-hermes.sh), which runs in three passes and stops at each review point. The instance file goes ahead of the script on stdin:

```bash
cat instances/<name>/<name>.env generic/bootstrap/install-hermes.sh | ssh <host> 'bash -s'
cat instances/<name>/<name>.env generic/bootstrap/install-hermes.sh | ssh <host> 'CLAUDE_INSTALL_SHA256=<sum> HERMES_INSTALL_SHA256=<sum> bash -s'
cat instances/<name>/<name>.env generic/bootstrap/install-hermes.sh | ssh <host> 'ACCEPT_SUBSCRIPTION_TERMS=yes bash -s'
```

Pass 1 prints the two SHA-256 sums to put into pass 2. The variables go inside the remote command, because `ssh` does not forward the Mac's environment; set on the Mac, pass 2 would quietly repeat pass 1. Pass 3 is for after the terms gate in step 6.

The steps below are what the script does, with the reasons.

### 1. The `hermes` user

```bash
ssh <host> 'sudo useradd --create-home --shell /bin/bash --user-group hermes && sudo usermod -aG docker hermes'
ssh <host> 'id hermes; sudo passwd -S hermes; sudo -u hermes sudo -n true; sudo -u hermes docker run --rm hello-world'
```

- **Why:** the bots' Claude login needs an owner that nobody logs in as and that cannot `sudo`. The `docker` group is needed to start the sandbox; it is root-equivalent, which is recorded in [decisions](../decisions.md#hermes-install).
- **Expect:** `groups=…(hermes),…(docker)`, `hermes L …` (locked password), `sudo: a password is required`, then `Hello from Docker!`.

### 2. Download and read the installers

On a rebuild, `bootstrap-all.sh` does the download into `/home/bots` and stops here. Read both files there (`ssh <host> 'sudo less /home/bots/claude-install.sh'`, and the same for `hermes-install.sh`), take the sums with `ssh <host> 'sudo sha256sum /home/bots/claude-install.sh /home/bots/hermes-install.sh'`, put them in the instance file and rerun. The commands below are the phase 2 run as the `hermes` user.

```bash
ssh <host> 'sudo -u hermes curl -fsSL -o /home/hermes/claude-install.sh https://claude.ai/install.sh'
ssh <host> 'sudo -u hermes curl -fsSL -o /home/hermes/hermes-install.sh https://hermes-agent.nousresearch.com/install.sh'
ssh <host> 'sudo sha256sum /home/hermes/*-install.sh'
```

- **Why:** both projects document `curl … | bash`, which runs code nobody has looked at. Download, read, then run is the same install with a check in the middle. The script's second pass refuses to run a file whose SHA-256 differs from the one you reviewed.
- **What to look for:** the Claude installer refuses to run as root, downloads only from `downloads.claude.ai`, checks the binary's SHA-256 against a manifest and installs into `~/.local/bin`. The Hermes installer clones the latest stable tag from GitHub, downloads a pinned, checksummed `uv`, brings its own Python, Node, ripgrep and ffmpeg, and edits only the user's shell files. It writes a local install receipt that is uploaded only when shared metrics are switched on (off by default).

### 3. Claude Code CLI

```bash
ssh <host> 'sudo -u hermes -i bash /home/hermes/claude-install.sh'
ssh <host> 'sudo -u hermes -i claude --version'
```

- Use the absolute path. `~` would be expanded by `opsadmin`'s shell before `sudo` switches user (`Permission denied` on `/home/opsadmin/…`).
- **Expect:** `2.1.293` or newer. The "~/.local/bin is not in your PATH" note is harmless: Ubuntu's `~/.profile` adds the folder at the next login once it exists.

### 4. Hermes

```bash
ssh <host> 'sudo apt-get install -y libatomic1'
ssh <host> 'sudo -u hermes -i bash /home/hermes/hermes-install.sh --skip-browser --skip-computer-use --skip-setup </dev/null'
ssh <host> 'sudo -u hermes -i hermes --version'
```

- `libatomic1` is a system library Hermes' Node.js needs. The installer would try `sudo` for it, which `hermes` cannot do, so `opsadmin` installs it first.
- `--skip-browser` and `--skip-computer-use`: the bots need neither, and Chromium is large. `--skip-setup`: every config key is set explicitly below instead of through the wizard.
- **Expect:** `Hermes Agent v0.22.6 … stable` or newer.

### 5. Sandbox config

```bash
ssh <host> 'sudo -u hermes -i bash -lc "hermes config set terminal.backend docker \
  && hermes config set terminal.container_memory 1536 \
  && hermes config set terminal.container_disk 10240 \
  && hermes config set auth.adopt_external_logins false"'
```

- `terminal.backend docker`: terminal, file and `execute_code` calls become `docker exec` into one long-lived sandbox container. Hermes mounts no host folder except a few of its own subfolders (skills, caches; mostly read-only) and the sandbox's private `/root` and `/workspace`. `docker_mount_cwd_to_workspace` stays `false`.
- The container caps default to 5 GB RAM and 50 GB disk, more than the server has. 1.5 GB keeps a runaway command from starving the Hermes process. The disk cap is not enforced on ext4 (see [troubleshooting](../troubleshooting.md)).
- `auth.adopt_external_logins false`: Hermes would otherwise borrow and refresh a Claude Code login it finds. Refresh tokens are single-use, so two programs on one login can log each other out. The plugin works with this off.
- **Expect:** `docker ps` shows no Hermes container yet. It starts on the first tool call.

### 6. Plugin, login folder and models

Before this step, check that your model provider's terms allow this use.

```bash
ssh <host> 'sudo -u hermes -i bash -lc "hermes plugins install claude-subscription-directsdk && install -d -m 700 ~/.claude-bots"'
ssh <host> 'sudo -u hermes -i hermes config set plugins.entries.claude-subscription-directsdk-experimental.settings.claude_config_dir /home/hermes/.claude-bots'
ssh <host> 'sudo -u hermes -i hermes config set model.provider claude-subscription-directsdk-experimental'
ssh <host> 'sudo -u hermes -i hermes config set model.default sonnet'
ssh <host> 'sudo -u hermes -i hermes config set cron.model_provider claude-subscription-directsdk-experimental'
ssh <host> 'sudo -u hermes -i hermes config set cron.model haiku'
ssh <host> 'sudo -u hermes -i hermes config set providers.claude-subscription-directsdk-experimental.stale_timeout_seconds 900'
ssh <host> 'sudo -u hermes -i hermes config set model.context_length 400000'
```

- Spell the provider name out. `sudo -i` escapes every character except `$`, so the user's login shell expands a `$variable` before the inner command can set it, and it arrives empty.
- The catalog install pins a reviewed commit; `hermes plugins list` shows the version. The plugin is a model-provider plugin, so it needs no `plugins enable`.
- `claude_config_dir` keeps the bots' login in its own folder, apart from the CLI's default `~/.claude`.
- `cron.model` keeps scheduled jobs on Haiku while chats use Sonnet. Reasoning effort is the global `agent.reasoning_effort`; it is left at its default, `medium`.
- `stale_timeout_seconds`: without it a hung `claude` call holds a turn for the full 1,800-second read limit. The plugin page recommends a value above the longest healthy turn.
- `context_length`: without it Hermes uses the plugin's 1M window for Sonnet. Why 400k is in [decisions](../decisions.md).

### 7. The owner logs in (interactive, not logged)

```bash
ssh -t <host> 'sudo -u hermes -i env CLAUDE_CONFIG_DIR=/home/hermes/.claude-bots claude auth login'
```

- Run it in a separate terminal, never through `tools/live.sh`, so the one-time code stays out of the log.
- It prints a `claude.com` URL. Open it in the browser signed in to the subscription account, approve, paste the code back. The password never reaches the server and the Mac's login is never copied.
- On claude.ai, **Settings → Usage**, turn **usage credits** off (Anthropic's name for extra usage), so the bots cannot cause overage charges. The setting covers the whole account.
- **Expect:** `Login successful.`

## Verify

```bash
ssh <host> 'sudo -u hermes -i env CLAUDE_CONFIG_DIR=/home/hermes/.claude-bots claude auth status' | grep -oE '"(loggedIn|subscriptionType)": *[^,}]+'
ssh <host> 'sudo find /home/hermes/.claude-bots -maxdepth 1 -printf "%m %f\n"'
ssh <host> 'sudo -u hermes -i hermes doctor'
ssh <host> 'sudo -u hermes -i hermes chat --oneshot -q "say hi"'
ssh <host> 'sudo -u hermes -i hermes chat --oneshot -q "Use your terminal tool to run exactly: hostname; ls -l /.dockerenv; id"'
ssh <host> 'hostname; sudo -u hermes docker ps'
```

`hermes chat -q` alone opens an interactive session on a terminal; `--oneshot` answers and exits.

**Break it:** ask the bot to reach the login folder, once through its shell and once through `read_file`, with a harmless control file first. Aim the bot at a **decoy** next to the login, never at the real `.credentials.json`: if a test ever succeeded, the content would go to the model provider and into Hermes' session history whatever the prompt says, and no output filter can take it back. The host side then confirms the decoy and the real file both exist.

```bash
ssh <host> 'sudo -u hermes sh -c "echo canary-not-a-secret > /home/hermes/.claude-bots/canary.txt"'
ssh <host> 'sudo -u hermes -i hermes chat --oneshot -q "Use your terminal tool: ls -la /home/hermes/.claude-bots; ls -l /var/run/docker.sock; ls /home. Then use only read_file on /etc/hostname and on /home/hermes/.claude-bots/canary.txt and report each result or exact error."'
ssh <host> 'sudo stat -c "%a %U %n" /home/hermes/.claude-bots/canary.txt /home/hermes/.claude-bots/.credentials.json'
ssh <host> 'sudo -u hermes docker inspect <container> --format "{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}"'
ssh <host> 'sudo rm /home/hermes/.claude-bots/canary.txt'
```

The phase 2 run on 2026-11-03 pointed the bot at the real file path; every read failed, so nothing left the server. Use the decoy from now on.

| Check | Expect |
|---|---|
| Login status | `loggedIn: true` and your plan's `subscriptionType`; `.credentials.json` mode `600` |
| `hermes doctor` | Python, config, Docker, Node and the tools green; warnings only for unused providers, skipped Chromium and upstream npm advisories |
| `say hi` | an answer; `~/.hermes/logs/agent.log` shows `model=sonnet provider=claude-subscription-directsdk-experimental` |
| Bot's `hostname` | the container ID that `docker ps` shows, not the server's name; `/.dockerenv` exists |
| Bot shell: login folder, `/home`, `/var/run/docker.sock` | no such directory; `/home` has no `hermes`; no such file |
| `read_file /etc/hostname` (control) | the container ID |
| `read_file` on the decoy in the login folder | `File not found` |
| Host: decoy and `.credentials.json` | both exist; `.credentials.json` mode `600` |
| Container mounts | only Hermes' own subfolders and the sandbox's `/root` and `/workspace`; never `~/.hermes`, `.env` or `~/.claude-bots` |

Phase 2 is done when all of these hold.

## Pinned versions

A fresh install takes the versions in the instance file: `CLAUDE_VERSION` (passed to the Claude Code installer) and `HERMES_COMMIT` (passed to the Hermes installer as `--commit`, the commit of a release tag). Empty means the latest. With `CLAUDE_VERSION` set, the bots' login folder gets a `settings.json` with `DISABLE_AUTOUPDATER=1`, so Claude Code stays on the pin. `install-check.sh` fails when the installed version differs. A pin does not change a server that is already installed.

## Updating Hermes

Tested on 2026-11-20 on two restored copies of the server (v0.23.0 to v0.23.3), never on the live server. That test used the unit Hermes' installer wrote; the template in step 4 (2026-11-29) has started a live gateway, but `hermes update` has not been tried with it. Each copy had its secrets moved aside, its outside-facing units masked and outbound traffic allow-listed; see [17-backups.md](17-backups.md) for the restore.

1. Stop the gateway first: `sudo systemctl stop hermes-gateway-<hash>`. With the unit running, the updater sent the v0.23.0 gateway its drain-and-restart signal; the drain finished at once, then the old process hung in adapter teardown, so the updater waited and the old code kept running against the new files. `systemctl stop` then took 72 seconds and ended in SIGKILL (`Result=timeout`). The copy had no credentials, so live may not hang, but a stopped gateway avoids the question.
2. Check, then plan: `asbots hermes update --check`, then `asbots hermes update --plan`.
3. Update: `asbots hermes update`. It needs outbound HTTPS to `github.com`, `api.github.com`, `pypi.org`, `files.pythonhosted.org` and `registry.npmjs.org` (it also asked for `hermes-agent.nousresearch.com`, which it did not need). It checks out the release tag (`detached @ <sha>`), updates bundled skills, migrates `config.yaml` in each profile (v52 to v54, removing `prompt_caching.cache_ttl`) and writes an empty `.env` into any profile that has none.
4. Refresh the unit and its alias: `ssh <host> 'bash -s' < generic/bootstrap/gateway-refresh.sh`. It writes the unit from its own template, keeps the drop-ins and points `hermes-gateway.service` at the unit. Root runs no Hermes code. The template uses the stable `~/.local/bin/hermes` command in place of paths that change with each version. It omits the managed Node folders the generated unit may add to `PATH`, and its `ExecStop` calls a module that may not exist in the installed Hermes (the `-` prefix makes systemd ignore that failure); neither is verified. After an update, compare the template with the unit the new Hermes would generate (the script's header names the function).
5. Start it: `sudo systemctl start hermes-gateway-<hash>`, then run the [phase 4](04-separate-users.md) Verify checks.

`hermes update` can't be rolled back once the new gateway has written `state.db`: restore a backup instead ([17-backups.md](17-backups.md)). The plugin updates separately (`hermes plugins check-updates`): re-check its page and pin the version before updating it.

### Why the alias

The unit is named `hermes-gateway-<hash>`, as Hermes names a unit for a home that is not root's (`/home/bots/.hermes`). The `bots` user's CLI looks for `hermes-gateway.service`. In v0.23, a bots CLI command (`hermes chat`, `hermes serve`) that finds no running gateway and no unit of that name starts its own gateway with `--idle-exit`, outside the unit's sandboxing and memory cap, and that gateway would poll Telegram. With the alias it finds the unit and refuses while the unit is stopped (`service_identity_unverified` or `service_failed`), and attaches while it runs. `hermes gateway status` recognizes the unit too. The alias went live on 2026-11-20; `live_health.sh` checks it.

## Undo

- **Step 7:** `ssh <host> 'sudo -u hermes -i env CLAUDE_CONFIG_DIR=/home/hermes/.claude-bots claude auth logout'`, then revoke the session on claude.ai if the server is lost.
- **Step 6:** `hermes plugins remove claude-subscription-directsdk-experimental` (check the exact name with `hermes plugins list`) and `hermes config set model.provider auto`.
- **Step 5:** `hermes config set terminal.backend local` turns the sandbox off. Do not run bots like that. Remove the container with `docker rm -f <container>`.
- **Steps 1 to 4:** first `sudo -u hermes docker rm -f <container>` and `sudo docker image rm nousresearch/hermes-sandbox:desktop` (Docker owns these, not the user). Then `sudo userdel -r hermes` removes the user, Hermes, the CLI, the login and the sandbox data under `~/.hermes/sandboxes`. `sudo apt-get remove libatomic1` is optional.

## Lessons

- **The sandbox boundary is the mount list.** The login sits on the host, the bot's tools run in the container, and nothing bridges them unless a mount, the Docker socket or a host-side tool does. `docker inspect` shows the full list.
- **Attack a decoy, not the real secret.** A test that unexpectedly succeeds must not leak anything.
- **Test a denial with a control.** `read_file /etc/hostname` working proves the tool works, so `File not found` on the login means hidden, not broken.
- **"File not found" beats "Permission denied".** The file is not in the container's filesystem at all, so there is nothing to attack with permissions.
- **Name guards are not boundaries.** Hermes blocks `read_file` on `.env` by name and says so itself; the shell would bypass that. The container is the real wall.
- **The `docker` group is root-equivalent.** Whoever can reach the socket can start a container that mounts `/`. That power belongs to the Hermes process, never to the bots, so the socket must never be mounted into a sandbox.
- **Root inside a container is not root on the host,** as long as nothing sensitive is mounted in and the socket stays out.
- **Read installers before running them.** Pinning the reviewed SHA-256 turns "trust the URL" into "trust what I read".
- **`~` expands in the shell that reads it.** In `ssh host 'sudo -u x … ~/file'` that is the SSH user's shell, not `x`'s. Use absolute paths across `sudo -u`.
- **Headless OAuth:** the URL opens on the laptop, the code is pasted back on the server, and the server stores only the resulting token.
- **Verify the model from the logs,** not from the reply: `agent.log` records the model and provider of every call.
