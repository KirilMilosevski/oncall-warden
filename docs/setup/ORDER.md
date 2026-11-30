# Rebuild order

The setup docs are numbered in the order they were built, which is not the order a rebuild needs: phase 2 installed Hermes for a `hermes` user with Docker, and phase 4 moved it to the `bots` user with rootless Podman. A rebuild goes straight to the `bots` design. This page is the order, and [`generic/bootstrap/bootstrap-all.sh`](../../generic/bootstrap/bootstrap-all.sh) runs the steps that can be scripted.

## Goal

A fresh Ubuntu 24.04 server, with only the repo, an instance file and the owner's accounts, ends with `chief` answering in Telegram. Then the owner adds the AWS, GitHub, vault backup and coder parts.

## Steps

Everything runs from one laptop, in a clone of this repo. Replace `<host>` with the SSH alias you pick for the server and `<name>` with your instance name. The commands are written for a Mac. On Linux, install `zsh` for `tools/live.sh`, and wherever a page uses the macOS Keychain (`security`) or `pbcopy`, use your own secret store and clipboard.

### 0. Before you start

| You need on the laptop | Why |
|---|---|
| `git`, `ssh`, `rsync`, `python3` 3.10 or newer, `jq` | the scripts |
| `envsubst` (package `gettext`; check with `command -v envsubst`) | `bootstrap-all.sh` fills the service templates with it, and macOS does not ship it |
| `zsh` | `tools/live.sh`, a wrapper that logs a command and its output |
| Terraform 1.9 or newer, the AWS CLI | the server and the AWS side |
| `hcloud`, the Hetzner CLI (optional) | to check which server types are on sale ([18](18-terraform.md), step 4b) |
| The Tailscale app | SSH reaches the server over your tailnet |

| You need as accounts | What it is for | Costs |
|---|---|---|
| Hetzner Cloud (or another VPS, [21](21-any-vps.md)) | the server | paid, [00](00-prerequisites.md), step 6, and 20% more for backups ([17](17-backups.md)) |
| AWS, with an admin profile in `eu-central-1` | alarms, and the read-only identity | your AWS usage; not measured here |
| Telegram | the bots | none |
| A Claude subscription, or an Anthropic API key | the model | your plan, or per token; usage per alarm was not measured. |
| GitHub: a fine-grained read token (optional), a private repo for the notes backup | PR leads, backup | none on the free plan this was built on |
| Tailscale | the only way in after setup | none on the free plan this was built on |

### 1. Before the script

1. The SSH key, the `~/.ssh/config` alias and the Hetzner project ([00](00-prerequisites.md), steps 1 to 3), with the alias's `User` set to `opsadmin`. Have ready what the wizard asks for: a Hetzner API token ([18](18-terraform.md), step 1), the bot token from BotFather ([03](03-telegram-gateway.md), step 2), your Telegram numeric ID (the wizard suggests a third-party ID bot; [03](03-telegram-gateway.md) step 4 finds it without one but needs the server, so in that case write the instance file by hand), the GitHub token ([10](10-github-tools.md), step 1) and the name of a private repo for the notes backup.
2. The instance file. Run `./setup` to write it: it asks for each value (or reads it from the environment), checks the AWS, Telegram, GitHub, Hetzner and Anthropic credentials with one read-only call each, writes the instance file and prints the manual steps that are left. It never saves a secret. It lists your AWS profiles to pick from and reports the profile's region (the AWS tools read `eu-central-1` only). If you give it a Hetzner token it also writes `hetzner.tfvars` ([18](18-terraform.md)); without a terminal, where every value comes from the environment, it writes that file only when `WRITE_HETZNER_TFVARS=yes` is set as well. If a run stops, your non-secret answers are kept in `instances/<name>/setup-draft.json` and offered as defaults next time. `./setup --check <name>` re-validates an existing instance file later without asking anything: it checks every credential that is in your environment (for example `TELEGRAM_BOT_TOKEN=… ./setup --check <name>`) and says which it skipped. Or by hand: copy [`instances/example.env`](../../instances/example.env) to `instances/<name>/<name>.env` and fill it in. Add `instances/<name>/deny-list.txt` with the private strings to keep out of the template ([conventions](../README.md#conventions)). `ENABLE_GITHUB` and `ENABLE_VAULT_SEARCH` (`yes` or `no`; anything else stops the script) switch the two optional modules off; with GitHub off, the alarm-link job is left out too. `ENABLE_SCANNER` (default `no`) adds the weekly security scan, which needs the coder ([23](23-scanner.md)). `ENABLE_SECURITY` (default `no`, needs `ENABLE_SCANNER=yes`) adds the `security` bot on top of it: a daily scan with known-exploited and EPSS data, and a second Telegram bot ([25](25-security-bot.md)). `SECURITY_POSTURE` (default `no`, needs `ENABLE_SECURITY=yes`, `POSTURE_ROLE_ARN` and the AWS module's read-only role) adds the nightly AWS posture scan. The AWS tools, the notes inbox and incident records are always installed. A switch decides what a fresh install gets; it does not remove a module already installed: on such a server `install-check.sh` fails on the module that is still there, and the bot keeps its MCP entry until it is removed by hand.
3. The server, its firewall and the key at Hetzner with Terraform ([18](18-terraform.md), steps 3 and 4b). Put the `ipv4` output into the alias's `HostName`. Then accept the new server's host key and wait for its first boot to finish, because the installer never answers that prompt itself:

    ```bash
    ssh -o StrictHostKeyChecking=accept-new <host> 'cloud-init status --wait'
    ```

    cloud-init creates `opsadmin` on a Terraform server. On a server made in the console, accept the key with `ssh -o StrictHostKeyChecking=accept-new -o User=root <host> true` instead: the script's first step creates `opsadmin`, logging in as root with the same key.

4. The AWS module (the read-only IAM user, the alarm queue and its alarms): [20](20-aws-terraform.md), after the server exists, because it needs the server's address. Put its `queue_url` output in the instance file as `AWS_TOOLS_QUEUE_URL`: the relay command in section 5 reads it from there. `bootstrap-all.sh` also runs with it empty, and the relay setup writes it to the server later. Use region `eu-central-1` in your AWS profile: the AWS tools read that region only, and it is not configurable yet. `AWS_TOOLS_BUDGETS` may stay empty.

### 2. Run it

```bash
tools/live.sh 'generic/bootstrap/bootstrap-all.sh <host> instances/<name>/<name>.env'
```

`./setup` ends with a list of what is left to do by hand. Place each secret when the installer stops and asks for it, not before: the files and users they go into do not exist yet.

Before the first run, copy `CLAUDE_VERSION` and `HERMES_COMMIT` from [`instances/ci/ci.env`](../../instances/ci/ci.env) if you want the versions the rebuild drill runs; empty lines install the latest. Leave the two `_SHA256` lines empty: the script then downloads both installers, prints their sums and stops, so you read what you are about to run.

It stops at each manual step with what to do, and exits 3. Do that step, then run the same command again. Every step is safe to run again, so a rerun passes over what is done. `generic/bootstrap/bootstrap-all.sh --list`, with no other argument, prints the steps, and `--skip a,b` passes over some, for example the Tailscale steps on a test server.

### 3. The order and what each step needs

```mermaid
flowchart TD
  admin --> sshd --> updates --> docker --> installers --> hermes
  docker --> firewall
  hermes --> tconf[telegram-config] --> gateway
  firewall --> gateway
  hermes --> notes --> tools --> cfg[chief-config]
  updates --> tailscale --> tsock[tailscale-socket]
  hermes --> login[claude-login]
  gateway --> token[telegram-token] --> start[start-gateway]
  login --> start
  cfg --> start --> jobs
```

| Step | Kind | Does | Needs |
|---|---|---|---|
| `admin` | script | `opsadmin` with the root key and passwordless sudo ([01](01-hardening.md), step 1) | the server |
| `sshd` | script | no root login, no passwords (01, step 2) | `admin` |
| `updates` | script | upgrades now, security updates and a 04:00 UTC reboot (01, step 3) | `sshd` |
| `docker` | script | Docker Engine (01, step 4) | `updates` |
| `installers` | **manual** | the script downloads both installers into `/home/bots`; read them, put their sums in the instance file and rerun ([02](02-hermes-install.md), step 2, says what to look for) | `docker` |
| `hermes` | script | the `bots` user (no login shell, lingering), rootless Podman, Claude Code, Hermes, the sandbox settings; with `--accept-subscription-terms`, the plugin and the models (with `HERMES_PROVIDER=anthropic`: the built-in provider and the models, no plugin and no terms) ([04](04-separate-users.md), steps 1 to 3; 02, steps 5 and 6) | `installers`; for the plugin, check that your model provider's terms allow this use |
| `firewall` | script | the sandbox firewall and the per-user rule ([03](03-telegram-gateway.md), step 7; 04, step 5) | `docker` |
| `telegram-config` | script | the allow-list and silence for strangers (03, step 5) | `hermes`, `TELEGRAM_ALLOWED_USERS` |
| `gateway` | script | the tool servers' log folders (`gateway-logdirs.sh`), the gateway unit, stopped, with its bot-user, hardening and memory drop-ins and the `hermes-gateway.service` alias (04, steps 8 and 11; 02, updating) | `hermes`, `firewall` |
| `notes` | script | the vault, the `chief` inbox and the note gate, not started; the bot's vault mounts ([05](05-vault.md), steps 2 and 5) | `hermes`, `NOTES_REPO` |
| `tools` | script | the AWS tools, plus the GitHub and vault tools unless switched off, not started ([06](06-aws-tools.md), [10](10-github-tools.md), [05](05-vault.md#vault-search)) | `notes` |
| `chief-config` | script | the bot's toolsets, MCP servers and no-network sandbox ([14](14-chief.md)) | `tools` |
| `tailscale` | **manual** | join the tailnet, move SSH to it, close port 22 (01, step 5) | `updates` |
| `tailscale-socket` | script | Tailscale's socket closed to the bots' user (04, step 6) | `tailscale` |
| `claude-login` | **manual** | `claude auth login` into the bots' login folder (04, step 4); with `HERMES_PROVIDER=anthropic`, the API key placed with `set-secret.sh` as `ANTHROPIC_API_KEY` instead | `hermes` |
| `telegram-token` | **manual** | the bot in BotFather, its token placed with `set-secret.sh` (03, steps 1 to 3) | `gateway` |
| `start-gateway` | script | the gateway runs: `chief` answers | `claude-login`, `telegram-token`, `chief-config` |
| `jobs` | script | the digest, the morning summary, the weekly report and the watchers ([scheduled jobs](../architecture.md#scheduled-jobs), 14) | `start-gateway` |
| `scanner` | script | with `ENABLE_SCANNER=yes` only, and after the coder: the weekly security scan ([23](23-scanner.md)); otherwise it does nothing | `jobs` |
| `security` | script | with `ENABLE_SECURITY=yes` only: the `security` bot, its read-only tool server, policy, audit log and daily job ([25](25-security-bot.md)); otherwise it does nothing | `scanner` |
| `security-token` | **manual** | with `ENABLE_SECURITY=yes` only: the second bot in BotFather, its token placed with `set-secret.sh ... TELEGRAM_BOT_TOKEN security` ([25](25-security-bot.md), step 2) | `security` |
| `posture` | script | with `SECURITY_POSTURE=yes` only: the `posture` user, hash-locked Prowler, the nightly timer and a network closed outside the run ([25](25-security-bot.md)); otherwise it does nothing | `security`, `POSTURE_ROLE_ARN` |
| `posture-key` | **manual** | with `SECURITY_POSTURE=yes` only: the runner's access key, made with `posture-key.sh` in a real terminal ([25](25-security-bot.md)) | `posture` |
| `check` | script | [`install-check.sh`](../../generic/bootstrap/install-check.sh): the bots' user, the gateway running, the sandbox firewall, the vault, the optional modules match their flags, the running gateway's sandbox can write the log folders, Podman's helper has a view in which containers can start, the pinned versions, no failed unit | `jobs` |

### 4. After the script: the owner's accounts

In this order. Each needs an account, a secret or an AWS write, so each stays a manual step. For a first alarm, section 5 has the commands for the two items it needs.

- [ ] The approver bot in BotFather, `set-gate-token.sh`, the vault backup repo and its deploy key, then `systemctl enable --now notes-gate` (05, steps 1, 3 and 4).
- [ ] The read-only IAM user and its policy come from the AWS module you applied in step 1 ([20](20-aws-terraform.md)). Make its key with `aws-tools-key.sh` and the token with `aws-tools-token.sh`, then start `hermes-aws-tools` (06, steps 3 and 4).
- [ ] With `ENABLE_GITHUB=yes`: the fine-grained GitHub token, `github-tools-key.sh`, `aws-tools-token.sh` with kind `github`, then start `hermes-github-tools` (10, steps 1, 3 and 4).
- [ ] The alarm queue and its two alarms come from the same module; `AWS_TOOLS_QUEUE_URL` is in your instance file. Run `alarm-relay-setup.sh <queue-url> <chat-id>` ([08](08-alarm-relay.md), step 3).
- [ ] The bot's `SOUL.md`: its identity and [`soul-vault.md`](../../generic/notes/soul-vault.md) (section 5, command 1), then restart the gateway.
- [ ] Optional, feature-frozen (fixes only): the coder. The GitHub App and the AWS trust conditions ([15, before step 1](15-coder.md#before-step-1-the-github-app-and-the-aws-trust)), then bubblewrap and [15](15-coder.md) from step 1.
- [ ] Optional, after the coder: `ENABLE_SCANNER=yes` in the instance file and `bootstrap-all.sh` again, for the weekly security scan ([23](23-scanner.md)).
- [ ] Optional, after the scanner: `ENABLE_SECURITY=yes` and `SECURITY_INTERNET_REPOS`, a second bot in BotFather, its token placed for the `security` profile, and `bootstrap-all.sh` again ([25](25-security-bot.md)).
- [ ] Optional, after the security bot: the AWS posture scan. Plan and apply the AWS module with `enable_security_posture=true` (the plan is read, and "ok to apply" is yours), `POSTURE_ROLE_ARN` and `SECURITY_POSTURE=yes` in the instance file, `bootstrap-all.sh`, then `posture-key.sh` and `bootstrap-all.sh` again ([25](25-security-bot.md)).
- [ ] Hetzner backups and one restore drill ([17](17-backups.md)).

### 5. The shortest path to a first alarm

Not everything above is needed to see an alarm in Telegram. Do step 1 (the instance file, the server, the AWS module) and step 2 (`bootstrap-all.sh` to the end). The installer stops once for Tailscale ([01](01-hardening.md), step 5). On a throwaway test server, pass `--skip tailscale,tailscale-socket` to leave SSH on its public port. Then give the bot its identity, make the AWS key and token, start the tool server and connect the relay. The approver bot, the vault backup, GitHub and the coder can wait.

Until the restart in step 4 below, the gateway's log repeats `Failed to connect to MCP server 'aws': ... ${AWS_TOOLS_TOKEN} ... is not set`, and that is expected. With `ENABLE_GITHUB=yes`, expect the same kind of line for `github` until the GitHub token is set up ([10](10-github-tools.md)).

1. The bot's identity (`SOUL.md`):

    ```bash
    cat generic/profiles/chief/SOUL.md generic/notes/soul-vault.md | ssh <host> 'sudo install -m 600 -o bots -g bots /dev/stdin /home/bots/.hermes/SOUL.md'
    ```

2. The collector's AWS key, in a real terminal and not through `tools/live.sh`. `<admin-profile>` is your AWS profile, and the user's name is the module's `collector_user` output:

    ```bash
    bash generic/bootstrap/aws-tools-key.sh <host> <admin-profile> <prefix>-hermes-collector
    ```

3. The token between the bot and the tool server, then the service:

    ```bash
    ssh <host> 'bash -s' < generic/bootstrap/aws-tools-token.sh
    ssh <host> 'sudo systemctl enable --now hermes-aws-tools'
    ```

4. The relay, then a restart of both services:

    ```bash
    set -a; source instances/<name>/<name>.env; set +a
    ssh <host> "bash -s -- '$AWS_TOOLS_QUEUE_URL' '$TELEGRAM_ALLOWED_USERS'" < generic/bootstrap/alarm-relay-setup.sh
    ssh <host> 'sudo systemctl restart hermes-aws-tools hermes-gateway.service'
    ```

Test it. This sets an alarm state in your AWS account, so you run it with your admin profile. `<prefix>` is your `AWS_TOOLS_NAME_PREFIX`:

```bash
aws cloudwatch set-alarm-state --profile <admin-profile> --region eu-central-1 --alarm-name <prefix>-hermes-dlq --state-value ALARM --state-reason "setup test"
```

Success is the alarm's message in your Telegram chat within a minute. If you passed `alarm_email` to the AWS module and clicked the confirmation mail, SNS emails you too. Put the alarm back with the same command and `--state-value OK`.

## Verify

The script's last step, `check`, tests the installed state, and every run ends with `== changes on the server:` and the files it changed ([`state-fingerprint.sh`](../../generic/bootstrap/state-fingerprint.sh) hashes what the install writes, never the content). A second run before the owner's logins prints `none`: every step is idempotent there, and the rebuild drill ([19](19-rebuild-drill.md)) fails if it does not. Once the gateway runs, the bot's own state (its database, its notes inbox) is left out, but a job or a setting it changes still shows. Then message the bot.

Rebuild drill, 2026-11-21: a fresh Ubuntu 24.04 CX23 behind a firewall that allowed SSH from the owner's IP only, with an instance file of made-up values and no secret on the server. The Tailscale steps were skipped, since joining the tailnet is the owner's login.

| Run | Result |
|---|---|
| 1 | `admin` to `docker` passed; stopped at `installers` with the two sums to review |
| 2 | Both installers matched their sums and installed; stopped at the subscription-terms check |
| 3 to 5 | With `--accept-subscription-terms`, three gaps, each fixed in the script that caused it: root-owned config backups in the bots' home, a rerun that reinstalled because the admin user cannot see into `/home/bots`, and a fresh vault with no `reviewed/` folder for the vault tools' check (see [troubleshooting](../troubleshooting.md)) |
| 6 | All 14 scripted steps passed; stopped at `claude-login` |
| 7 | The same command again: every step passed in 83 seconds, no warnings, stopped at `claude-login` |

After run 7: `bots` has no login shell and no extra groups, the gateway unit is enabled with its `hermes-gateway.service` alias and stays stopped, the sandbox firewall is active with the two per-user jumps, `bots` can read the vault, and no file in the bots' home belongs to root. A throwaway unit also showed that systemd's `EnvironmentFile=` strips the double quotes around `CODER_ALLOWED_TOOLS`. The steps after the gates (`start-gateway`, `jobs`) need a real login and token, so the drill did not run them. The server existed for 16 minutes.

## Undo

Delete the server. The script writes nothing on the Mac.

## Lessons

- A rebuild order is a graph, not the build history. The docs were written as the design changed, so following them top to bottom installs a design that was later replaced.
- A manual step the script can check is better than one it trusts: the script stops at the gate, says what to do, and the rerun finds out whether it was done.
